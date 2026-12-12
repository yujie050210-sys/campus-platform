//! M4-A 桌面原生壳安全与协议专项集成测试（全部采用合成 loopback mock 与内存凭据后端）。
//! 覆盖：API Origin 校验、导航白名单、凭据双侧 CAS 与卸载清理、Rust 环回网关全部正负例、
//! 上游 SSE 增量解析与空流终态错误、64 消息 + 256 KiB 双界背压、以及提醒输入上限与限流去重。

use campus_desktop_lib::config::{
    is_allowed_main_navigation, validate_and_normalize_api_origin,
};
use campus_desktop_lib::credentials::{
    account_for_origin, cleanup_service_entries_on_uninstall, sha256_hex, CredentialBackend,
    CredentialStore,
};
use campus_desktop_lib::desktop::{
    validate_reminders_batch, NotificationGate, ReminderDescriptorInput, ReminderKind,
    RemindersSyncRequest,
};
use campus_desktop_lib::local_gateway::{
    build_whitelisted_chat_body, reject_arbitrary_url_input, validate_request_id,
    ChatMessageInput, ChatStartRequest, GatewayPreset, GatewayStreamEvent, GatewayTimeouts,
    LocalGatewayManager, LoopbackHost, LoopbackTarget, ERR_BACKPRESSURE, ERR_CANCELLED,
    ERR_INVALID_RESPONSE, ERR_INVALID_TARGET, ERR_REDIRECT_BLOCKED, ERR_RESPONSE_TOO_LARGE,
    ERR_TIMEOUT,
};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::{IpAddr, Ipv4Addr, TcpListener};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

// ============================================================================
// 辅助工具：合成 loopback TCP mock 与内存凭据后端
// ============================================================================

struct MockServer {
    port: u16,
    captured_requests: Arc<Mutex<Vec<String>>>,
}

impl MockServer {
    fn spawn<F>(handler: F) -> Self
    where
        F: Fn(&str, &mut std::net::TcpStream) + Send + Sync + 'static,
    {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).expect("bind loopback");
        let port = listener.local_addr().unwrap().port();
        let captured = Arc::new(Mutex::new(Vec::new()));
        let captured_clone = Arc::clone(&captured);
        let handler = Arc::new(handler);

        thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let mut stream = stream;
                let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
                let mut buf = vec![0u8; 16_384];
                let n = stream.read(&mut buf).unwrap_or(0);
                let req_text = String::from_utf8_lossy(&buf[..n]).to_string();
                captured_clone.lock().unwrap().push(req_text.clone());
                handler(&req_text, &mut stream);
            }
        });

        Self {
            port,
            captured_requests: captured,
        }
    }

    fn target(&self, preset: GatewayPreset) -> LoopbackTarget {
        LoopbackTarget::try_new_loopback(IpAddr::V4(Ipv4Addr::LOCALHOST), self.port, preset)
            .expect("valid loopback target")
    }
}

#[derive(Default)]
struct MemoryCredentialBackend {
    map: Mutex<HashMap<String, String>>,
}

impl CredentialBackend for MemoryCredentialBackend {
    fn get(&self, account: &str) -> Result<Option<String>, String> {
        Ok(self.map.lock().unwrap().get(account).cloned())
    }

    fn set(&self, account: &str, token: &str) -> Result<(), String> {
        self.map
            .lock()
            .unwrap()
            .insert(account.to_string(), token.to_string());
        Ok(())
    }

    fn delete(&self, account: &str) -> Result<bool, String> {
        Ok(self.map.lock().unwrap().remove(account).is_some())
    }
}

fn make_chat_req(request_id: &str, preset: GatewayPreset) -> ChatStartRequest {
    ChatStartRequest {
        request_id: request_id.to_string(),
        preset,
        loopback_host: LoopbackHost::Ipv4,
        model: "qwen2.5:7b".to_string(),
        messages: vec![ChatMessageInput {
            role: "user".to_string(),
            content: "你好，请总结课程重点".to_string(),
        }],
        temperature: Some(0.2),
        max_tokens: Some(512),
        top_p: Some(0.9),
    }
}

async fn collect_stream_events(
    mgr: &LocalGatewayManager,
    target: LoopbackTarget,
    req: ChatStartRequest,
) -> Vec<GatewayStreamEvent> {
    collect_stream_events_with_limits(mgr, target, req, 64, 262_144, Duration::ZERO).await
}

async fn collect_stream_events_with_limits(
    mgr: &LocalGatewayManager,
    target: LoopbackTarget,
    req: ChatStartRequest,
    channel_slots: usize,
    byte_budget: usize,
    consumer_delay: Duration,
) -> Vec<GatewayStreamEvent> {
    let events = Arc::new(Mutex::new(Vec::<GatewayStreamEvent>::new()));
    let done_notify = Arc::new(tokio::sync::Notify::new());
    let events_cb = Arc::clone(&events);
    let notify_cb = Arc::clone(&done_notify);

    let res = mgr
        .start_chat_at(target, req, channel_slots, byte_budget, move |ev| {
            if !consumer_delay.is_zero() {
                std::thread::sleep(consumer_delay);
            }
            let is_terminal = matches!(
                ev,
                GatewayStreamEvent::Done(_) | GatewayStreamEvent::Error(_)
            );
            events_cb.lock().unwrap().push(ev);
            if is_terminal {
                notify_cb.notify_one();
            }
        })
        .await;
    assert!(res.is_ok(), "start_chat_at failed: {res:?}");

    tokio::time::timeout(Duration::from_secs(5), done_notify.notified())
        .await
        .expect("stream did not emit terminal event within 5s");
    let out = events.lock().unwrap().clone();
    out
}

// ============================================================================
// 1. API Origin 校验与主窗口导航白名单（V3 / V12 / P2-01 / P2-02）
// ============================================================================

#[test]
fn api_origin_validation_and_normalization() {
    // Release 仅允许纯 https Origin，统一小写 + 剥离默认 :443
    assert_eq!(
        validate_and_normalize_api_origin("HTTPS://Campus.Example.COM:443/", false).unwrap(),
        "https://campus.example.com"
    );
    assert_eq!(
        validate_and_normalize_api_origin("https://campus.example.com:8443", false).unwrap(),
        "https://campus.example.com:8443"
    );

    // Release 严禁 HTTP loopback 与各种畸形输入
    for bad in [
        "",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "https://user:pass@campus.example.com",
        "https://campus.example.com/api/v1",
        "https://campus.example.com?a=1",
        "https://campus.example.com#frag",
        "https://campus.example.com.",
        "https://*.example.com",
        "https://campus.example.com\n",
        "https://2130706433",
        "https://0x7f000001",
    ] {
        assert!(
            validate_and_normalize_api_origin(bad, false).is_err(),
            "release must reject: {bad}"
        );
    }

    // 验收模式仅允许显式端口的 loopback HTTP
    assert_eq!(
        validate_and_normalize_api_origin("http://127.0.0.1:8000", true).unwrap(),
        "http://127.0.0.1:8000"
    );
    assert_eq!(
        validate_and_normalize_api_origin("http://localhost:8080/", true).unwrap(),
        "http://localhost:8080"
    );
    assert_eq!(
        validate_and_normalize_api_origin("http://[::1]:8000", true).unwrap(),
        "http://[::1]:8000"
    );
    assert!(validate_and_normalize_api_origin("http://127.0.0.1", true).is_err());
    assert!(validate_and_normalize_api_origin("http://10.0.0.1:8000", true).is_err());
    assert!(validate_and_normalize_api_origin("http://127.0.0.2:8000", true).is_err());
}

#[test]
fn main_window_navigation_blocks_remote_urls() {
    let local = url::Url::parse("http://tauri.localhost/today").unwrap();
    assert!(is_allowed_main_navigation(&local));

    let remote_https = url::Url::parse("https://evil.example/phish").unwrap();
    assert!(!is_allowed_main_navigation(&remote_https));

    let remote_other_port = url::Url::parse("http://127.0.0.1:9999/").unwrap();
    assert!(!is_allowed_main_navigation(&remote_other_port));
}

// ============================================================================
// 2. Credential Store 双侧 CAS 竞态与已知 Origin 卸载清理（V4 / V13 / P1-02 / P1-09 / P2-10 / P2-11）
// ============================================================================

#[test]
fn credential_store_dual_cas_and_uninstall_known_origins() {
    let tmp_dir = std::env::temp_dir().join(format!(
        "m4a_cred_test_{}",
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&tmp_dir);
    let backend = Arc::new(MemoryCredentialBackend::default());
    let store = CredentialStore::with_backend(backend.clone(), tmp_dir.clone());

    let origin = "https://campus.example.com";
    let origin_old = "https://old-campus.example.com";

    // sha256_hex 产出精确 64 字符小写 hex
    let digest = sha256_hex("abc");
    assert_eq!(
        digest,
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    );

    // 1) 冷启动 load -> gen=0
    let loaded0 = store.load_token(origin).unwrap();
    assert_eq!(loaded0.token, None);
    assert_eq!(loaded0.gen, 0);

    // 2) 新会话 save(B, expected_gen=0) 成功 -> gen=1
    let saved_b = store.save_token(origin, "token-user-B", 0).unwrap();
    assert!(saved_b.saved);
    assert_eq!(saved_b.gen, 1);
    let hash_b = saved_b.token_sha256.clone().unwrap();

    // 3) P2-10 负例：延迟旧 save(A, expected_gen=0) 晚到 -> 拒绝覆盖 B！
    let stale_save_a = store.save_token(origin, "token-user-A", 0).unwrap();
    assert!(!stale_save_a.saved);
    assert_eq!(stale_save_a.gen, 1);
    assert_eq!(
        store.load_token(origin).unwrap().token.as_deref(),
        Some("token-user-B")
    );

    // 4) P1-02 负例：旧会话 clear(old_hash, gen=0) 或错 hash 晚到 -> 绝不误删 B！
    let stale_clear_1 = store
        .clear_token(origin, &sha256_hex("token-user-A"), 0)
        .unwrap();
    assert!(!stale_clear_1.cleared);
    let stale_clear_2 = store
        .clear_token(origin, &sha256_hex("token-user-A"), 1)
        .unwrap();
    assert!(!stale_clear_2.cleared);
    assert_eq!(
        store.load_token(origin).unwrap().token.as_deref(),
        Some("token-user-B")
    );

    // 5) 正确 CAS clear(hash_b, gen=1) 成功 -> gen=2
    let cleared = store.clear_token(origin, &hash_b, 1).unwrap();
    assert!(cleared.cleared);
    assert_eq!(cleared.gen, 2);
    assert_eq!(store.load_token(origin).unwrap().token, None);

    // 6) P1-08 / P2-11 卸载清理：双 origin（旧 + 当前）全部清除，且不碰无关条目
    let _ = store.save_token(origin_old, "token-old-realm", 0).unwrap();
    let _ = store.save_token(origin, "token-cur-realm", 2).unwrap();
    backend.set("unrelated:other-app", "keep-me").unwrap();

    let removed = cleanup_service_entries_on_uninstall(&tmp_dir, Some(origin), backend.as_ref());
    assert_eq!(removed, 2);
    assert_eq!(backend.get(&account_for_origin(origin_old)).unwrap(), None);
    assert_eq!(backend.get(&account_for_origin(origin)).unwrap(), None);
    assert_eq!(
        backend.get("unrelated:other-app").unwrap().as_deref(),
        Some("keep-me")
    );

    let _ = std::fs::remove_dir_all(&tmp_dir);
}

// ============================================================================
// 3. Rust 环回网关安全边界（V10 / P0-07 / P1-04 / P2-03 / P2-13）
// ============================================================================

#[test]
fn preset_urls_and_arbitrary_url_rejection() {
    assert_eq!(
        LoopbackTarget::from_preset(GatewayPreset::Magpie, LoopbackHost::Ipv4).models_url(),
        "http://127.0.0.1:3425/v1/models"
    );
    assert_eq!(
        LoopbackTarget::from_preset(GatewayPreset::Ollama, LoopbackHost::Localhost).models_url(),
        "http://127.0.0.1:11434/v1/models"
    );
    assert_eq!(
        LoopbackTarget::from_preset(GatewayPreset::Lmstudio, LoopbackHost::Ipv6)
            .chat_completions_url(),
        "http://[::1]:1234/v1/chat/completions"
    );

    for bad in [
        "http://169.254.169.254:80/latest/meta-data",
        "http://127.0.0.2:11434/v1",
        "http://127.0.0.1:8080/v1",
        "http://127.0.0.1:11434/admin",
        "http://user:pass@127.0.0.1:11434/v1",
        "http://127.0.0.1:11434/v1?x=1",
        "http://127.0.0.1:11434/v1#frag",
        "https://127.0.0.1:11434/v1",
        "http://evil.example:11434/v1",
    ] {
        let err = reject_arbitrary_url_input(bad).unwrap_err();
        assert_eq!(err.code, ERR_INVALID_TARGET, "must reject {bad}");
    }

    // request_id 校验（P2-03）
    assert!(validate_request_id("req_1234").is_ok());
    assert!(validate_request_id("short").is_err());
    assert!(validate_request_id(&"a".repeat(65)).is_err());
    assert!(validate_request_id("bad/id:1234").is_err());

    // 消息数与载荷大小校验
    let mut big_req = make_chat_req("req_oversize_1", GatewayPreset::Ollama);
    big_req.messages = (0..33)
        .map(|i| ChatMessageInput {
            role: "user".to_string(),
            content: format!("msg {i}"),
        })
        .collect();
    assert_eq!(
        build_whitelisted_chat_body(&big_req).unwrap_err().code,
        ERR_INVALID_TARGET
    );
}

#[tokio::test]
async fn list_models_openai_ollama_fallback_redirect_and_size_cap() {
    let mgr = LocalGatewayManager::new();

    // 1) OpenAI /v1/models 正例 + 去重 + 200 项截断 + 零校园凭据透传
    let server = MockServer::spawn(|_req, stream| {
        let mut items = Vec::new();
        for i in 0..215 {
            items.push(format!(r#"{{"id":"model-{i}"}}"#));
        }
        items.push(r#"{"id":"model-0"}"#.to_string());
        let body = format!(r#"{{"data":[{}]}}"#, items.join(","));
        let resp = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        );
        let _ = stream.write_all(resp.as_bytes());
    });
    let out = mgr
        .list_models_at(server.target(GatewayPreset::Magpie))
        .await
        .unwrap();
    assert_eq!(out.endpoint_used, "/v1/models");
    assert_eq!(out.models.len(), 200);
    let req_raw = server.captured_requests.lock().unwrap()[0].to_ascii_lowercase();
    assert!(!req_raw.contains("authorization:"));
    assert!(!req_raw.contains("cookie:"));

    // 2) Ollama /v1/models 404 回退 /api/tags
    let ollama = MockServer::spawn(|req, stream| {
        if req.starts_with("GET /v1/models ") {
            let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
        } else {
            let body = r#"{"models":[{"name":"qwen2.5:7b"},{"model":"llama3.2:3b"}]}"#;
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            let _ = stream.write_all(resp.as_bytes());
        }
    });
    let out = mgr
        .list_models_at(ollama.target(GatewayPreset::Ollama))
        .await
        .unwrap();
    assert_eq!(out.endpoint_used, "/api/tags");
    assert_eq!(out.models, vec!["qwen2.5:7b", "llama3.2:3b"]);

    // 3) 302 重定向拦截
    let redirect = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        );
    });
    let err = mgr
        .list_models_at(redirect.target(GatewayPreset::Lmstudio))
        .await
        .unwrap_err();
    assert_eq!(err.code, ERR_REDIRECT_BLOCKED);

    // 4) > 1 MiB 响应超限拦截
    let huge = MockServer::spawn(|_req, stream| {
        let body = "a".repeat(1_048_577);
        let resp = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        );
        let _ = stream.write_all(resp.as_bytes());
    });
    let err = mgr
        .list_models_at(huge.target(GatewayPreset::Magpie))
        .await
        .unwrap_err();
    assert_eq!(err.code, ERR_RESPONSE_TOO_LARGE);
}

#[tokio::test]
async fn sse_incremental_utf8_crlf_comments_multiline_data_and_done() {
    let mgr = LocalGatewayManager::new();
    let server = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
        );
        // 注释行 + \r\n + 跨 TCP 块切分的多字节 UTF-8「中」(0xE4 0xB8 0xAD) + 多行 data:
        let frame1 = ": keep-alive\r\ndata: {\"choices\":[{\"delta\":{\"content\":\"你好";
        let _ = stream.write_all(frame1.as_bytes());
        let _ = stream.flush();
        // 把「文」(E6 96 87) 拆成两半跨块发送
        let _ = stream.write_all(&[0xE6, 0x96]);
        let _ = stream.flush();
        thread::sleep(Duration::from_millis(15));
        let _ = stream.write_all(&[0x87]);
        let _ = stream.write_all(b"\"}}]}\r\n\r\n");
        let _ = stream.flush();

        // 多行 data: 拼接为一个合法 JSON 帧 + finish_reason + [DONE]
        let frame2 = "data: {\"choices\":[{\"delta\":\ndata: {\"content\":\"[1]\"},\"finish_reason\":\"stop\"}]}\n\ndata: [DONE]\n\n";
        let _ = stream.write_all(frame2.as_bytes());
        let _ = stream.flush();
    });

    let events = collect_stream_events(
        &mgr,
        server.target(GatewayPreset::Ollama),
        make_chat_req("req_utf8_ok_1", GatewayPreset::Ollama),
    )
    .await;

    let done = events.last().expect("terminal event");
    match done {
        GatewayStreamEvent::Done(d) => {
            assert_eq!(d.text, "你好文[1]");
            assert_eq!(d.finish_reason.as_deref(), Some("stop"));
        }
        other => panic!("expected Done, got {other:?}"),
    }
}

#[tokio::test]
async fn sse_empty_streams_and_malformed_frames_always_emit_terminal_error() {
    let mgr = LocalGatewayManager::new();

    // P1-04 四类空流/畸形终态用例：均必须产出 LOCAL_GATEWAY_INVALID_RESPONSE 终态错误
    let cases: Vec<(&str, Vec<u8>)> = vec![
        ("only_done", b"data: [DONE]\n\n".to_vec()),
        (
            "usage_only_done",
            b"data: {\"choices\":[],\"usage\":{\"total_tokens\":5}}\n\ndata: [DONE]\n\n".to_vec(),
        ),
        (
            "empty_content_finish",
            b"data: {\"choices\":[{\"delta\":{\"content\":\"\"},\"finish_reason\":\"stop\"}]}\n\ndata: [DONE]\n\n"
                .to_vec(),
        ),
        (
            "premature_eof",
            b"data: {\"choices\":[{\"delta\":{\"content\":\"half\"}}]}\n\n".to_vec(),
        ),
        ("malformed_json", b"data: {not-json}\n\n".to_vec()),
        (
            "missing_choices",
            b"data: {\"id\":\"cmpl-1\"}\n\n".to_vec(),
        ),
        (
            "sse_error_event",
            b"event: error\ndata: {\"message\":\"upstream secret\"}\n\n".to_vec(),
        ),
        (
            "invalid_utf8",
            vec![
                b'd', b'a', b't', b'a', b':', b' ', 0xFF, 0xFE, b'\n', b'\n',
            ],
        ),
    ];

    for (name, body) in cases {
        let body_clone = body.clone();
        let server = MockServer::spawn(move |_req, stream| {
            let _ = stream.write_all(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
            );
            let _ = stream.write_all(&body_clone);
            let _ = stream.flush();
        });
        let req_id = format!("req_case_{name}");
        let events = collect_stream_events(
            &mgr,
            server.target(GatewayPreset::Magpie),
            make_chat_req(&req_id, GatewayPreset::Magpie),
        )
        .await;
        match events.last() {
            Some(GatewayStreamEvent::Error(e)) => {
                assert_eq!(e.code, ERR_INVALID_RESPONSE, "case={name}");
                assert!(!e.message.contains("upstream secret"), "must desensitize");
            }
            other => panic!("case={name}: expected Error, got {other:?}"),
        }
    }
}

#[tokio::test]
async fn sse_frame_64kib_and_4000_char_limits_return_response_too_large() {
    let mgr = LocalGatewayManager::new();

    // 1) 单帧 > 64 KiB -> 统一 LOCAL_GATEWAY_RESPONSE_TOO_LARGE（P1-04）
    let big_frame_server = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
        );
        let pad = "x".repeat(66_000);
        let frame = format!("data: {{\"choices\":[{{\"delta\":{{\"content\":\"{pad}\"}}}}]}}\n\n");
        let _ = stream.write_all(frame.as_bytes());
        let _ = stream.flush();
    });
    let evs = collect_stream_events(
        &mgr,
        big_frame_server.target(GatewayPreset::Ollama),
        make_chat_req("req_frame_64k", GatewayPreset::Ollama),
    )
    .await;
    match evs.last() {
        Some(GatewayStreamEvent::Error(e)) => assert_eq!(e.code, ERR_RESPONSE_TOO_LARGE),
        other => panic!("expected RESPONSE_TOO_LARGE, got {other:?}"),
    }

    // 2) 累计回答 > 4000 Unicode 字符 -> LOCAL_GATEWAY_RESPONSE_TOO_LARGE
    let over_4000_server = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
        );
        let chunk = "字".repeat(500);
        for _ in 0..9 {
            let frame = format!(
                "data: {{\"choices\":[{{\"delta\":{{\"content\":\"{chunk}\"}}}}]}}\n\n"
            );
            if stream.write_all(frame.as_bytes()).is_err() {
                break;
            }
            let _ = stream.flush();
        }
        let _ = stream.write_all(b"data: [DONE]\n\n");
    });
    let evs = collect_stream_events(
        &mgr,
        over_4000_server.target(GatewayPreset::Ollama),
        make_chat_req("req_chars_4001", GatewayPreset::Ollama),
    )
    .await;
    match evs.last() {
        Some(GatewayStreamEvent::Error(e)) => assert_eq!(e.code, ERR_RESPONSE_TOO_LARGE),
        other => panic!("expected RESPONSE_TOO_LARGE, got {other:?}"),
    }
}

#[tokio::test]
async fn chat_redirect_non2xx_timeout_cancel_concurrency_and_dual_backpressure() {
    let fast_mgr = LocalGatewayManager::with_timeouts(GatewayTimeouts {
        connect: Duration::from_secs(2),
        models_total: Duration::from_secs(2),
        chat_first_byte: Duration::from_millis(200),
        chat_idle: Duration::from_millis(200),
        chat_total: Duration::from_secs(5),
    });

    // 1) Chat 302 重定向 -> LOCAL_GATEWAY_REDIRECT_BLOCKED
    let redir = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 302 Found\r\nLocation: http://example.com/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        );
    });
    let evs = collect_stream_events(
        &fast_mgr,
        redir.target(GatewayPreset::Magpie),
        make_chat_req("req_chat_302", GatewayPreset::Magpie),
    )
    .await;
    assert!(matches!(
        evs.last(),
        Some(GatewayStreamEvent::Error(e)) if e.code == ERR_REDIRECT_BLOCKED
    ));

    // 2) 非 2xx 错误脱敏 -> LOCAL_GATEWAY_INVALID_RESPONSE
    let err500 = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 21\r\nConnection: close\r\n\r\nINTERNAL_SECRET_TRACE",
        );
    });
    let evs = collect_stream_events(
        &fast_mgr,
        err500.target(GatewayPreset::Magpie),
        make_chat_req("req_chat_500", GatewayPreset::Magpie),
    )
    .await;
    match evs.last() {
        Some(GatewayStreamEvent::Error(e)) => {
            assert_eq!(e.code, ERR_INVALID_RESPONSE);
            assert!(!e.message.contains("INTERNAL_SECRET_TRACE"));
        }
        other => panic!("expected INVALID_RESPONSE, got {other:?}"),
    }

    // 3) 首字节超时 -> LOCAL_GATEWAY_TIMEOUT
    let slow = MockServer::spawn(|_req, _stream| {
        thread::sleep(Duration::from_millis(600));
    });
    let evs = collect_stream_events(
        &fast_mgr,
        slow.target(GatewayPreset::Magpie),
        make_chat_req("req_timeout_1", GatewayPreset::Magpie),
    )
    .await;
    assert!(matches!(
        evs.last(),
        Some(GatewayStreamEvent::Error(e)) if e.code == ERR_TIMEOUT
    ));

    // 4) 幂等取消 + 2 路并发上限 + 重复 request_id 拒绝
    let hold_mgr = LocalGatewayManager::new();
    let hold_srv = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
        );
        let _ = stream.flush();
        thread::sleep(Duration::from_secs(3));
    });
    let cancel_events = Arc::new(Mutex::new(Vec::<GatewayStreamEvent>::new()));
    let cancel_notify = Arc::new(tokio::sync::Notify::new());
    let ce = Arc::clone(&cancel_events);
    let cn = Arc::clone(&cancel_notify);
    hold_mgr
        .start_chat_at(
            hold_srv.target(GatewayPreset::Ollama),
            make_chat_req("req_conc_01", GatewayPreset::Ollama),
            64,
            262_144,
            move |ev| {
                let term = matches!(
                    ev,
                    GatewayStreamEvent::Done(_) | GatewayStreamEvent::Error(_)
                );
                ce.lock().unwrap().push(ev);
                if term {
                    cn.notify_one();
                }
            },
        )
        .await
        .unwrap();

    // 重复 request_id 拒绝
    let dup_err = hold_mgr
        .start_chat_at(
            hold_srv.target(GatewayPreset::Ollama),
            make_chat_req("req_conc_01", GatewayPreset::Ollama),
            64,
            262_144,
            |_| {},
        )
        .await
        .unwrap_err();
    assert_eq!(dup_err.code, ERR_INVALID_TARGET);

    // 第 2 路允许
    hold_mgr
        .start_chat_at(
            hold_srv.target(GatewayPreset::Ollama),
            make_chat_req("req_conc_02", GatewayPreset::Ollama),
            64,
            262_144,
            |_| {},
        )
        .await
        .unwrap();

    // 第 3 路被并发上限 2 拒绝 -> LOCAL_GATEWAY_BACKPRESSURE
    let cap_err = hold_mgr
        .start_chat_at(
            hold_srv.target(GatewayPreset::Ollama),
            make_chat_req("req_conc_03", GatewayPreset::Ollama),
            64,
            262_144,
            |_| {},
        )
        .await
        .unwrap_err();
    assert_eq!(cap_err.code, ERR_BACKPRESSURE);

    // 幂等取消第 1 路
    assert!(hold_mgr.cancel("req_conc_01").await.unwrap().cancelled);
    assert!(!hold_mgr.cancel("req_conc_01").await.unwrap().cancelled);
    tokio::time::timeout(Duration::from_secs(2), cancel_notify.notified())
        .await
        .expect("cancelled stream must emit terminal error");
    assert!(matches!(
        cancel_events.lock().unwrap().last(),
        Some(GatewayStreamEvent::Error(e)) if e.code == ERR_CANCELLED
    ));
    hold_mgr.cancel_all().await;

    // 5) P2-13 字节信号量背压触发（紧缩 64B 字节窗口 + 慢消费者）
    let burst_srv = MockServer::spawn(|_req, stream| {
        let _ = stream.write_all(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
        );
        for _ in 0..20 {
            let _ = stream.write_all(
                b"data: {\"choices\":[{\"delta\":{\"content\":\"123456789012345678901234567890\"}}]}\n\n",
            );
            let _ = stream.flush();
        }
        let _ = stream.write_all(b"data: [DONE]\n\n");
    });
    let bp_events = collect_stream_events_with_limits(
        &hold_mgr,
        burst_srv.target(GatewayPreset::Ollama),
        make_chat_req("req_bp_bytes", GatewayPreset::Ollama),
        64,
        40,
        Duration::from_millis(80),
    )
    .await;
    assert!(matches!(
        bp_events.last(),
        Some(GatewayStreamEvent::Error(e)) if e.code == ERR_BACKPRESSURE
    ));
}

// ============================================================================
// 4. 提醒输入上限与内部通知限流去重（V11 / P2-07）
// ============================================================================

#[test]
fn reminders_input_limits_and_notification_gate() {
    let now_ms: i64 = 1_764_500_000_000;

    // 超 200 项整批拒绝
    let over_count = RemindersSyncRequest {
        items: (0..201)
            .map(|i| ReminderDescriptorInput {
                dedup_key: format!("ddl_due:task_{i}"),
                kind: ReminderKind::DdlDue,
                due_at_ms: now_ms + 60_000,
                title: "DDL 提醒".to_string(),
                body: "有一项截止任务即将到期".to_string(),
                route_path: Some("/today".to_string()),
            })
            .collect(),
    };
    assert_eq!(
        validate_reminders_batch(&over_count, now_ms).unwrap_err().code,
        "REMINDERS_INVALID_INPUT"
    );

    // 单项校验：非法 title/body/dedup_key/due_at/route_path 被剔除，合法项通过并批内去重
    let mixed = RemindersSyncRequest {
        items: vec![
            ReminderDescriptorInput {
                dedup_key: "class_soon:2026-12-01:m1".to_string(),
                kind: ReminderKind::ClassSoon,
                due_at_ms: now_ms + 900_000,
                title: "课前 15 分钟提醒".to_string(),
                body: "即将开始课程，请提前做好准备".to_string(),
                route_path: Some("/timetable".to_string()),
            },
            ReminderDescriptorInput {
                dedup_key: "class_soon:2026-12-01:m1".to_string(), // 重复 key 去重
                kind: ReminderKind::ClassSoon,
                due_at_ms: now_ms + 900_000,
                title: "课前 15 分钟提醒".to_string(),
                body: "重复项".to_string(),
                route_path: Some("/timetable".to_string()),
            },
            ReminderDescriptorInput {
                dedup_key: "bad key with space".to_string(),
                kind: ReminderKind::DdlDue,
                due_at_ms: now_ms + 60_000,
                title: "非法 key".to_string(),
                body: "应拒绝".to_string(),
                route_path: None,
            },
            ReminderDescriptorInput {
                dedup_key: "ddl_due:too_far".to_string(),
                kind: ReminderKind::DdlDue,
                due_at_ms: now_ms + 49 * 3_600 * 1000, // 超未来 48h
                title: "超窗口".to_string(),
                body: "应拒绝".to_string(),
                route_path: None,
            },
            ReminderDescriptorInput {
                dedup_key: "ddl_due:bad_route".to_string(),
                kind: ReminderKind::DdlDue,
                due_at_ms: now_ms + 60_000,
                title: "非法路由".to_string(),
                body: "应拒绝".to_string(),
                route_path: Some("//evil.example/phish".to_string()),
            },
        ],
    };
    let (accepted, rejected) = validate_reminders_batch(&mixed, now_ms).unwrap();
    assert_eq!(accepted.len(), 1);
    assert_eq!(rejected, 3);

    // 限流（2/s，突发 4）与 30 分钟冷却去重
    let mut gate = NotificationGate::new();
    let t0 = Instant::now();
    assert!(gate.try_allow("k1", t0));
    assert!(!gate.try_allow("k1", t0 + Duration::from_secs(60))); // 冷却内拒绝
    assert!(gate.try_allow("k2", t0));
    assert!(gate.try_allow("k3", t0));
    assert!(gate.try_allow("k4", t0));
    assert!(!gate.try_allow("k5", t0)); // 超出突发 4 被限流
    assert!(gate.try_allow("k5", t0 + Duration::from_millis(600))); // 补充 1.2 令牌后放行
}
