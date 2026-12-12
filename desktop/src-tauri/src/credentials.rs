//! Windows Credential Manager 凭据存取、sha2 摘要计算、save/clear 双侧 CAS 与卸载定向清理。
//!
//! 安全红线（D4 / D5 / P1-02 / P1-08 / P1-09 / P2-10 / P2-11）：
//! - service 固定为 `com.yujie.campus.desktop`，account 为 `session:<normalized_api_origin>`；
//! - 使用获批的 `sha2 = "0.10.9"` + 手写小写 hex 编码（不引 `hex` crate），仅返回摘要，绝不写日志；
//! - IPC 层严禁暴露 `force:true`，save 与 clear 均经 per-origin 串行 Mutex + CAS；
//! - 卸载清理仅作为 Rust 内部非 IPC 函数，按 `known_origins` 逐项 `Entry::delete_credential`。

use crate::config::{clear_known_origins, load_metadata, record_known_origin};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

pub const CREDENTIAL_SERVICE: &str = "com.yujie.campus.desktop";
const MAX_TOKEN_BYTES: usize = 4096;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CredentialError {
    pub code: String,
    pub message: String,
}

impl CredentialError {
    fn invalid(message: impl Into<String>) -> Self {
        Self {
            code: "CREDENTIAL_INVALID_INPUT".to_string(),
            message: message.into(),
        }
    }

    fn store_error() -> Self {
        Self {
            code: "CREDENTIAL_STORE_ERROR".to_string(),
            message: "凭据存储操作失败，请重试".to_string(),
        }
    }
}

/// 计算 UTF-8 字符串的 SHA-256 小写 64 字符 hex 摘要（P1-09：手写 hex，不引入 `hex` crate）。
pub fn sha256_hex(input: &str) -> String {
    let digest = Sha256::digest(input.as_bytes());
    let mut out = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{byte:02x}");
    }
    out
}

pub fn account_for_origin(normalized_origin: &str) -> String {
    format!("session:{normalized_origin}")
}

/// 抽象凭据后端：生产走 Windows Credential Manager (`keyring`), 测试可注入内存后端验证双侧 CAS 竞态。
pub trait CredentialBackend: Send + Sync {
    fn get(&self, account: &str) -> Result<Option<String>, String>;
    fn set(&self, account: &str, token: &str) -> Result<(), String>;
    fn delete(&self, account: &str) -> Result<bool, String>;
}

/// Windows 原生 Credential Manager 后端（`keyring` + `windows-native`）。
#[derive(Debug, Default)]
pub struct WindowsKeyringBackend;

impl CredentialBackend for WindowsKeyringBackend {
    fn get(&self, account: &str) -> Result<Option<String>, String> {
        let entry = keyring::Entry::new(CREDENTIAL_SERVICE, account)
            .map_err(|_| "keyring_init_failed".to_string())?;
        match entry.get_password() {
            Ok(val) => Ok(Some(val)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(_) => Err("keyring_read_failed".to_string()),
        }
    }

    fn set(&self, account: &str, token: &str) -> Result<(), String> {
        let entry = keyring::Entry::new(CREDENTIAL_SERVICE, account)
            .map_err(|_| "keyring_init_failed".to_string())?;
        entry
            .set_password(token)
            .map_err(|_| "keyring_write_failed".to_string())
    }

    fn delete(&self, account: &str) -> Result<bool, String> {
        let entry = keyring::Entry::new(CREDENTIAL_SERVICE, account)
            .map_err(|_| "keyring_init_failed".to_string())?;
        match entry.delete_credential() {
            Ok(()) => Ok(true),
            Err(keyring::Error::NoEntry) => Ok(false),
            Err(_) => Err("keyring_delete_failed".to_string()),
        }
    }
}

#[derive(Debug, Default)]
struct OriginState {
    current_token_sha256: Option<String>,
    current_gen: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct LoadTokenResult {
    pub token: Option<String>,
    pub token_sha256: Option<String>,
    pub gen: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SaveTokenResult {
    pub saved: bool,
    pub token_sha256: Option<String>,
    pub gen: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ClearTokenResult {
    pub cleared: bool,
    pub gen: u64,
}

/// 按 Origin 串行化并实施 save/clear 双侧 CAS 的凭据管理器。
pub struct CredentialStore {
    backend: Arc<dyn CredentialBackend>,
    app_data_dir: PathBuf,
    locks: Mutex<HashMap<String, Arc<Mutex<OriginState>>>>,
}

impl CredentialStore {
    pub fn new_windows(app_data_dir: PathBuf) -> Self {
        Self::with_backend(Arc::new(WindowsKeyringBackend), app_data_dir)
    }

    pub fn with_backend(backend: Arc<dyn CredentialBackend>, app_data_dir: PathBuf) -> Self {
        Self {
            backend,
            app_data_dir,
            locks: Mutex::new(HashMap::new()),
        }
    }

    fn origin_lock(&self, origin: &str) -> Arc<Mutex<OriginState>> {
        let mut guard = self.locks.lock().unwrap_or_else(|e| e.into_inner());
        guard
            .entry(origin.to_string())
            .or_insert_with(|| Arc::new(Mutex::new(OriginState::default())))
            .clone()
    }

    fn validate_origin(origin: &str) -> Result<String, CredentialError> {
        let trimmed = origin.trim();
        if trimmed.is_empty()
            || trimmed.len() > 256
            || trimmed
                .chars()
                .any(|c| c.is_whitespace() || c.is_control() || c == '\u{007f}')
        {
            return Err(CredentialError::invalid("凭据 Origin 参数无效"));
        }
        Ok(trimmed.to_string())
    }

    fn validate_sha256_hex(hex: &str) -> Result<String, CredentialError> {
        let lower = hex.trim().to_ascii_lowercase();
        if lower.len() != 64 || !lower.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(CredentialError::invalid("凭据摘要格式无效"));
        }
        Ok(lower)
    }

    /// 读取凭据并同步当前内存快照与 `gen`。
    pub fn load_token(&self, origin: &str) -> Result<LoadTokenResult, CredentialError> {
        let origin = Self::validate_origin(origin)?;
        let account = account_for_origin(&origin);
        let lock = self.origin_lock(&origin);
        let mut state = lock.lock().unwrap_or_else(|e| e.into_inner());

        let token = self
            .backend
            .get(&account)
            .map_err(|_| CredentialError::store_error())?;
        let token_sha256 = token.as_deref().map(sha256_hex);
        state.current_token_sha256 = token_sha256.clone();

        Ok(LoadTokenResult {
            token,
            token_sha256,
            gen: state.current_gen,
        })
    }

    /// Save 侧 CAS 条件写（P2-10）：仅当 `expected_gen == current_gen` 时才写入并递增 `gen`。
    pub fn save_token(
        &self,
        origin: &str,
        token: &str,
        expected_gen: u64,
    ) -> Result<SaveTokenResult, CredentialError> {
        let origin = Self::validate_origin(origin)?;
        let clean_token = token.trim();
        if clean_token.is_empty()
            || clean_token.len() > MAX_TOKEN_BYTES
            || clean_token
                .chars()
                .any(|c| c.is_control() || c.is_whitespace())
        {
            return Err(CredentialError::invalid("会话令牌格式无效"));
        }

        let account = account_for_origin(&origin);
        let lock = self.origin_lock(&origin);
        let mut state = lock.lock().unwrap_or_else(|e| e.into_inner());

        if expected_gen != state.current_gen {
            return Ok(SaveTokenResult {
                saved: false,
                token_sha256: None,
                gen: state.current_gen,
            });
        }

        self.backend
            .set(&account, clean_token)
            .map_err(|_| CredentialError::store_error())?;
        let hash = sha256_hex(clean_token);
        state.current_gen = state.current_gen.saturating_add(1);
        state.current_token_sha256 = Some(hash.clone());
        let _ = record_known_origin(&self.app_data_dir, &origin);

        Ok(SaveTokenResult {
            saved: true,
            token_sha256: Some(hash),
            gen: state.current_gen,
        })
    }

    /// Clear 侧严格 CAS（P1-02）：IPC 严禁 `force:true`，必须同时匹配 `expected_token_sha256` 与 `expected_gen`。
    pub fn clear_token(
        &self,
        origin: &str,
        expected_token_sha256: &str,
        expected_gen: u64,
    ) -> Result<ClearTokenResult, CredentialError> {
        let origin = Self::validate_origin(origin)?;
        let expected_hash = Self::validate_sha256_hex(expected_token_sha256)?;
        let account = account_for_origin(&origin);
        let lock = self.origin_lock(&origin);
        let mut state = lock.lock().unwrap_or_else(|e| e.into_inner());

        if expected_gen != state.current_gen {
            return Ok(ClearTokenResult {
                cleared: false,
                gen: state.current_gen,
            });
        }

        // 核验 Credential Manager 现存值摘要，防止状态未曾 load 时误删其他凭据。
        let stored_hash = match self
            .backend
            .get(&account)
            .map_err(|_| CredentialError::store_error())?
        {
            Some(existing) => Some(sha256_hex(&existing)),
            None => None,
        };

        if stored_hash.as_deref() != Some(expected_hash.as_str()) {
            state.current_token_sha256 = stored_hash;
            return Ok(ClearTokenResult {
                cleared: false,
                gen: state.current_gen,
            });
        }

        let deleted = self
            .backend
            .delete(&account)
            .map_err(|_| CredentialError::store_error())?;
        state.current_gen = state.current_gen.saturating_add(1);
        state.current_token_sha256 = None;

        Ok(ClearTokenResult {
            cleared: deleted,
            gen: state.current_gen,
        })
    }
}

/// 内部非 IPC 卸载清理函数（P1-08 / P2-11）：
/// 仅由 `campus-desktop.exe --cleanup-credentials` 在 NSIS `NSIS_HOOK_PREUNINSTALL` 调用。
/// 按 `known_origins` + `last_api_origin` + `compile_time_origin` 去重列表逐个 `delete_credential`，
/// 不引入 `windows-sys`，绝不枚举其他软件凭据，绝不删除 `%APPDATA%` 业务文件。
pub fn cleanup_service_entries_on_uninstall(
    app_data_dir: &Path,
    compile_time_origin: Option<&str>,
    backend: &dyn CredentialBackend,
) -> usize {
    let meta = load_metadata(app_data_dir);
    let mut targets: HashSet<String> = meta.known_origins.into_iter().collect();
    if let Some(last) = meta.last_api_origin {
        if !last.trim().is_empty() {
            targets.insert(last);
        }
    }
    if let Some(ct) = compile_time_origin {
        if !ct.trim().is_empty() {
            targets.insert(ct.to_string());
        }
    }

    let mut deleted_count = 0usize;
    for origin in targets {
        let account = account_for_origin(&origin);
        if matches!(backend.delete(&account), Ok(true)) {
            deleted_count += 1;
        }
    }
    let _ = clear_known_origins(app_data_dir);
    deleted_count
}
