//! Paceline: stores the latest quota snapshot and serves one read-only page.

#[cfg(not(unix))]
compile_error!("Paceline relies on Unix file permissions and supports Linux and macOS only.");

use std::{
    collections::HashSet,
    env,
    error::Error,
    fs::{self, DirBuilder, OpenOptions},
    io::{ErrorKind, Write},
    net::Ipv4Addr,
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::Duration,
};

use axum::{
    Router,
    body::Bytes,
    extract::{DefaultBodyLimit, FromRequest, Request, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::get,
};
use chrono::DateTime;
use jsonschema::Validator;
use rusqlite::{Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use subtle::ConstantTimeEq;

const DEFAULT_PORT: u16 = 4780;
const MAX_BODY_BYTES: usize = 64 * 1024;
const BODY_TIMEOUT: Duration = Duration::from_secs(10);
const SCHEMA: &str = include_str!("../schema/snapshot.schema.json");

type AnyError = Box<dyn Error + Send + Sync>;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Snapshot {
    schema_version: u8,
    synthetic: bool,
    captured_at: String,
    quotas: Vec<Quota>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Quota {
    id: String,
    label: String,
    unit: String,
    used: f64,
    limit: f64,
    window_start: String,
    window_end: String,
}

struct App {
    db: Mutex<Connection>,
    schema: Validator,
    token: String,
    hosts: [String; 2],
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), AnyError> {
    let port = match env::var("PACELINE_PORT") {
        Ok(value) => value
            .parse()
            .map_err(|_| "PACELINE_PORT must be a port number")?,
        Err(_) => DEFAULT_PORT,
    };
    let dir = data_dir()?;
    prepare_private_dir(&dir)?;
    let token_path = dir.join("token");
    let token = load_or_create_token(&token_path)?;
    let db = Connection::open(dir.join("paceline.sqlite3"))?;
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS latest (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            snapshot TEXT NOT NULL
        ) STRICT;",
    )?;
    let schema = jsonschema::validator_for(&serde_json::from_str(SCHEMA)?)
        .map_err(|error| error.to_string())?;

    let listener = tokio::net::TcpListener::bind((Ipv4Addr::LOCALHOST, port)).await?;
    let port = listener.local_addr()?.port();
    let app = Arc::new(App {
        db: Mutex::new(db),
        schema,
        token,
        hosts: [format!("127.0.0.1:{port}"), format!("localhost:{port}")],
    });

    let router = Router::new()
        .route("/", get(index))
        .route("/style.css", get(style))
        .route("/app.js", get(script))
        .route("/api/snapshot", get(read_snapshot).put(write_snapshot))
        .layer(DefaultBodyLimit::max(MAX_BODY_BYTES))
        .layer(middleware::from_fn_with_state(app.clone(), guard))
        .with_state(app);

    println!("Paceline is running at http://127.0.0.1:{port}/");
    println!("Write token file: {}", token_path.display());
    axum::serve(listener, router).await?;
    Ok(())
}

fn data_dir() -> Result<PathBuf, AnyError> {
    if let Some(dir) = env::var_os("PACELINE_DATA_DIR").filter(|dir| !dir.is_empty()) {
        return Ok(dir.into());
    }
    let home = env::var_os("HOME")
        .filter(|home| !home.is_empty())
        .ok_or("Set PACELINE_DATA_DIR or HOME")?;
    Ok(PathBuf::from(home).join(".local/share/paceline"))
}

fn prepare_private_dir(dir: &Path) -> Result<(), AnyError> {
    DirBuilder::new().recursive(true).mode(0o700).create(dir)?;
    if fs::metadata(dir)?.permissions().mode() & 0o077 != 0 {
        return Err("The data directory must be private. Run chmod 700 on it.".into());
    }
    Ok(())
}

/// Error messages here must never include the token.
fn load_or_create_token(path: &Path) -> Result<String, AnyError> {
    match OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)
    {
        Ok(mut file) => {
            let mut bytes = [0u8; 32];
            getrandom::fill(&mut bytes).map_err(|_| "No system randomness available")?;
            let token: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
            file.write_all(token.as_bytes())?;
            file.sync_all()?;
            Ok(token)
        }
        Err(error) if error.kind() == ErrorKind::AlreadyExists => {
            let metadata = fs::symlink_metadata(path)?;
            if !metadata.is_file() || metadata.permissions().mode() & 0o077 != 0 {
                return Err("The token must be a regular file with mode 600".into());
            }
            let token = fs::read_to_string(path)?.trim().to_owned();
            if token.len() != 64 || !token.bytes().all(|byte| byte.is_ascii_hexdigit()) {
                return Err("The token file is damaged. Delete it and restart.".into());
            }
            Ok(token)
        }
        Err(error) => Err(error.into()),
    }
}

/// Refuses non-loopback hosts and cross-origin requests, then adds security headers.
async fn guard(State(app): State<Arc<App>>, request: Request, next: Next) -> Response {
    let mut response = match refusal(&app, &request) {
        Some(message) => (StatusCode::FORBIDDEN, message).into_response(),
        None => next.run(request).await,
    };
    let headers = response.headers_mut();
    for (name, value) in [
        (
            "content-security-policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; \
             img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        ),
        ("cache-control", "no-store"),
        ("cross-origin-opener-policy", "same-origin"),
        ("cross-origin-resource-policy", "same-origin"),
        ("referrer-policy", "no-referrer"),
        ("x-content-type-options", "nosniff"),
    ] {
        headers.insert(name, HeaderValue::from_static(value));
    }
    response
}

fn refusal(app: &App, request: &Request) -> Option<&'static str> {
    let headers = request.headers();
    let Some(host) = single(headers, "host") else {
        return Some("Exactly one Host header is required\n");
    };
    let known = |name: &str| app.hosts.iter().any(|allowed| allowed == name);
    if !known(host) || request.uri().authority().is_some_and(|a| !known(a.as_str())) {
        return Some("Host is not allowed\n");
    }
    if headers.contains_key("origin")
        && single(headers, "origin") != Some(format!("http://{host}").as_str())
    {
        return Some("Cross-origin requests are not allowed\n");
    }
    // Following a link to the page is fine. Any other cross-site request is not.
    let site = headers.get("sec-fetch-site");
    let same_origin = site.is_none_or(|site| site == "same-origin" || site == "none");
    let opens_page = request.uri().path() == "/"
        && headers.get("sec-fetch-mode").is_some_and(|mode| mode == "navigate");
    if !same_origin && !opens_page {
        return Some("Cross-origin requests are not allowed\n");
    }
    None
}

fn single<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let value = values.next()?.to_str().ok()?;
    values.next().is_none().then_some(value)
}

async fn index() -> impl IntoResponse {
    asset("text/html; charset=utf-8", include_str!("../static/index.html"))
}

async fn style() -> impl IntoResponse {
    asset("text/css; charset=utf-8", include_str!("../static/style.css"))
}

async fn script() -> impl IntoResponse {
    asset("text/javascript; charset=utf-8", include_str!("../static/app.js"))
}

fn asset(content_type: &'static str, body: &'static str) -> impl IntoResponse {
    ([(header::CONTENT_TYPE, content_type)], body)
}

async fn read_snapshot(State(app): State<Arc<App>>) -> Response {
    let found = app.db.lock().map_err(|_| ()).and_then(|db| {
        db.query_row("SELECT snapshot FROM latest WHERE id = 1", [], |row| {
            row.get::<_, String>(0)
        })
        .optional()
        .map_err(|_| ())
    });
    match found {
        Ok(Some(json)) => ([(header::CONTENT_TYPE, "application/json")], json).into_response(),
        Ok(None) => StatusCode::NO_CONTENT.into_response(),
        Err(()) => (StatusCode::INTERNAL_SERVER_ERROR, "Storage error\n").into_response(),
    }
}

async fn write_snapshot(State(app): State<Arc<App>>, request: Request) -> Response {
    // Check the token before reading any of the body.
    if !authorized(&app, request.headers()) {
        return (
            StatusCode::UNAUTHORIZED,
            [(header::WWW_AUTHENTICATE, "Bearer")],
            "A valid write token is required\n",
        )
            .into_response();
    }
    if single(request.headers(), "content-type") != Some("application/json") {
        return (
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "Content-Type must be application/json\n",
        )
            .into_response();
    }
    let body = match tokio::time::timeout(BODY_TIMEOUT, Bytes::from_request(request, &())).await {
        Ok(Ok(body)) => body,
        Ok(Err(rejection)) => return rejection.into_response(),
        Err(_) => return (StatusCode::REQUEST_TIMEOUT, "Body took too long\n").into_response(),
    };
    let json = match validate(&app.schema, &body) {
        Ok(json) => json,
        Err(message) => {
            return (StatusCode::UNPROCESSABLE_ENTITY, format!("{message}\n")).into_response();
        }
    };
    let saved = app.db.lock().is_ok_and(|db| {
        db.execute(
            "INSERT INTO latest (id, snapshot) VALUES (1, ?1)
             ON CONFLICT (id) DO UPDATE SET snapshot = excluded.snapshot",
            [json],
        )
        .is_ok()
    });
    if saved {
        StatusCode::NO_CONTENT.into_response()
    } else {
        (StatusCode::INTERNAL_SERVER_ERROR, "Storage error\n").into_response()
    }
}

fn authorized(app: &App, headers: &HeaderMap) -> bool {
    single(headers, "authorization")
        .and_then(|value| value.strip_prefix("Bearer "))
        .is_some_and(|token| token.as_bytes().ct_eq(app.token.as_bytes()).into())
}

/// Checks the schema first, then the rules a JSON Schema cannot express.
fn validate(schema: &Validator, body: &[u8]) -> Result<String, String> {
    let value = serde_json::from_slice(body).map_err(|_| "Body is not valid JSON")?;
    if let Some(error) = schema.iter_errors(&value).next() {
        return Err(format!("Schema mismatch at \"{}\"", error.instance_path));
    }
    let snapshot: Snapshot =
        serde_json::from_value(value).map_err(|_| "Body does not match the snapshot format")?;

    let time = |text: &str| {
        DateTime::parse_from_rfc3339(text).map_err(|_| "Timestamps must be real UTC dates")
    };
    let captured = time(&snapshot.captured_at)?;
    let mut ids = HashSet::new();
    for quota in &snapshot.quotas {
        if !ids.insert(&quota.id) {
            return Err("Quota ids must be unique".into());
        }
        let (start, end) = (time(&quota.window_start)?, time(&quota.window_end)?);
        if start >= end || captured < start || captured > end {
            return Err("captured_at must fall inside every quota window".into());
        }
    }
    serde_json::to_string(&snapshot).map_err(|_| "Could not store the snapshot".into())
}
