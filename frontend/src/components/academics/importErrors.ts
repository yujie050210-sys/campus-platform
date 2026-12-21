import { ApiError } from "../../api/client";

export type ImportStage = "preview" | "commit";

export type ImportErrorRecovery =
  | "unauthorized"
  | "keep_form"
  | "back_to_picking"
  | "retry_preview"
  | "confirm_same_key"
  | "restart_repreview"
  | "reset_idle_repreview"
  | "already_committed"
  | "unknown_terminal";

export interface ErrorDetailItem {
  label: string;
  value: string;
}

export interface ClassifiedImportError {
  code: string;
  status: number | null;
  requestId: string;
  title: string;
  message: string;
  actionHint: string;
  detailItems: ErrorDetailItem[];
  recovery: ImportErrorRecovery;
  stopOldKey: boolean;
  autoRetryable: boolean;
  isUnknownCode: boolean;
  isNetworkError: boolean;
}

const KNOWN_413_CODES = new Set([
  "FILE_TOO_LARGE",
  "TEXT_TOO_LARGE",
  "PDF_TOO_MANY_PAGES",
  "PDF_TOO_MANY_ANNOTATIONS",
  "PDF_TEXT_TOO_LONG",
  "PDF_TOO_MANY_OBJECTS",
  "PDF_STREAM_BUDGET_EXCEEDED",
  "PDF_NESTING_TOO_DEEP",
  "PDF_CONTAINER_TOO_LARGE",
  "XLSX_ZIP_BUDGET_EXCEEDED",
]);

const KNOWN_415_CODES = new Set(["UNSUPPORTED_CONTENT_TYPE", "XLSX_FEATURE_UNSUPPORTED"]);

const KNOWN_400_CODES = new Set([
  "XML_DTD_FORBIDDEN",
  "XLSX_INVALID_XML",
  "XLSX_FORBIDDEN_PART",
  "XLSX_EXTERNAL_LINK_FORBIDDEN",
  "XLSX_ENCRYPTED_PART",
  "XLSX_UNSAFE_PATH",
  "INVALID_XLSX_CONTAINER",
  "PDF_INVALID",
  "PDF_ENCRYPTED_UNSUPPORTED",
  "PDF_ATTACHMENT_FORBIDDEN",
  "PDF_ACTIVE_CONTENT_FORBIDDEN",
  "INVALID_JSON",
  "MALFORMED_MULTIPART",
  "INVALID_TEXT_ENCODING",
  "INVALID_FILE_SIGNATURE",
  "BINARY_OR_NULL_BYTES_FORBIDDEN",
  "HTML_CONTENT_FORBIDDEN",
  "LEGACY_XLS_UNSUPPORTED",
]);

const KNOWN_422_CODES = new Set([
  "INPUT_FORMAT_MISMATCH",
  "TERM_MISMATCH",
  "INVALID_LAYOUT",
  "TOO_MANY_ROWS",
  "TOO_MANY_COLUMNS",
  "TOO_FEW_COLUMNS",
  "TOO_MANY_SHEETS",
  "TOO_MANY_CELLS",
  "CELL_TOO_LONG",
  "ROW_WIDTH_MISMATCH",
  "UNMAPPED_COLUMN",
  "DUPLICATE_COLUMN",
  "DUPLICATE_RECORD_KEY",
  "NO_DATA_ROWS",
  "PDF_NO_PAGES",
  "PDF_HEADER_MISMATCH",
  "PDF_ROW_COLUMN_MISMATCH",
  "PDF_FIELD_DELIMITER_CONFLICT",
  "INSUFFICIENT_EXTRACTABLE_TEXT",
  "IDENTITY_SOURCE_FORBIDDEN",
  "IDENTITY_NOT_SUBMITTABLE",
  "UNSUPPORTED_SOURCE_PROFILE",
  "UNKNOWN_FIELD",
  "AMBIGUOUS_INPUT",
  "FILE_REQUIRED",
  "MISSING_FIELD",
  "TYPE_MISMATCH",
  "VALIDATION_ERROR",
  "INVALID_NUMBER",
  "FIELD_TOO_LONG",
  "FIELD_OUT_OF_RANGE",
  "SCORE_DERIVATION_CONFLICT",
  "CONFIRMATION_REQUIRED",
  "COMMIT_PAYLOAD_FORBIDDEN",
  "INVALID_XLSX",
  "TABLE_NOT_FOUND",
  "INVALID_TERM_SENTINEL",
]);

const KNOWN_409_CODES = new Set([
  "MUTATION_IN_PROGRESS",
  "IMPORT_RETRY_LATER",
  "REVISION_CONFLICT",
  "MUTATION_KEY_CONFLICT",
  "MUTATION_KEY_INVALID",
  "PREVIEW_HASH_MISMATCH",
  "SCOPE_MISMATCH",
  "BATCH_EXPIRED",
  "BATCH_SUPERSEDED",
  "BATCH_NOT_EDITABLE",
  "BATCH_ALREADY_COMMITTED",
]);

type ApiErrorLike = {
  code: string;
  status: number;
  message: string;
  requestId?: string;
  detail?: Record<string, unknown>;
};

function asApiErrorLike(error: unknown): ApiErrorLike | null {
  if (error instanceof ApiError) {
    return {
      code: error.code,
      status: error.status,
      message: error.message,
      requestId: error.requestId || "",
      detail: error.detail || {},
    };
  }
  if (
    error !== null &&
    typeof error === "object" &&
    typeof (error as { status?: unknown }).status === "number" &&
    typeof (error as { code?: unknown }).code === "string"
  ) {
    const candidate = error as {
      code: string;
      status: number;
      message?: unknown;
      requestId?: unknown;
      detail?: unknown;
    };
    return {
      code: candidate.code,
      status: candidate.status,
      message: typeof candidate.message === "string" ? candidate.message : `请求失败（${candidate.status}）`,
      requestId: typeof candidate.requestId === "string" ? candidate.requestId : "",
      detail:
        candidate.detail && typeof candidate.detail === "object"
          ? (candidate.detail as Record<string, unknown>)
          : {},
    };
  }
  return null;
}

export function extractErrorDetails(detail: Record<string, unknown> | undefined): ErrorDetailItem[] {
  if (!detail || typeof detail !== "object") return [];
  const items: ErrorDetailItem[] = [];
  const handled = new Set<string>();

  const pushScalar = (key: string, label: string) => {
    if (key in detail && detail[key] !== undefined && detail[key] !== null && detail[key] !== "") {
      items.push({ label, value: String(detail[key]) });
      handled.add(key);
    }
  };

  const pushList = (key: string, label: string) => {
    const val = detail[key];
    if (Array.isArray(val) && val.length > 0) {
      items.push({ label, value: val.map((item) => String(item)).join("、") });
      handled.add(key);
    }
  };

  pushScalar("sheet", "工作表 (sheet)");
  pushScalar("row", "位置 (row)");
  pushScalar("first_row", "首次出现位置");
  pushScalar("line", "文本行 (line)");
  pushScalar("index", "记录索引 (index)");
  pushScalar("field", "字段 (field)");
  pushList("fields", "字段列表 (fields)");
  pushList("columns", "未识别列 (columns)");
  pushScalar("part", "部件 (part)");

  for (const [key, value] of Object.entries(detail)) {
    if (handled.has(key) || value === undefined || value === null || value === "") continue;
    const text = typeof value === "string" ? value : JSON.stringify(value);
    items.push({ label: key, value: text });
  }
  return items;
}

/**
 * 依据冻结 §4.6 与 §4.7 将后端 ApiError / 网络异常分流到各阶段唯一恢复动作：
 * - 不假定非 ApiError 带 code/request_id
 * - commit 未知结果仅保存原批+原键手动确认；preview 网络/5xx 只允许重试 preview
 * - 终态与 MUTATION_KEY_INVALID 立即停止原请求与旧键
 * - 未知 code 原样展示 code + message（附 request_id），不猜文案，停止自动重试
 */
export function classifyImportError(error: unknown, stage: ImportStage): ClassifiedImportError {
  const apiErr = asApiErrorLike(error);

  if (!apiErr) {
    if (stage === "preview") {
      return {
        code: "",
        status: null,
        requestId: "",
        title: "预览请求失败（无 HTTP 响应）",
        message:
          error instanceof Error && error.message
            ? `连接中断或网络异常：${error.message}`
            : "网络异常或连接中断，未能取得预览响应。",
        actionHint: "未收到服务端预览结果，可直接重新发起预览；不会执行提交。",
        detailItems: [],
        recovery: "retry_preview",
        stopOldKey: false,
        autoRetryable: false,
        isUnknownCode: false,
        isNetworkError: true,
      };
    }
    return {
      code: "",
      status: null,
      requestId: "",
      title: "提交结果未知（网络中断或无响应）",
      message:
        error instanceof Error && error.message
          ? `提交请求未收到明确响应：${error.message}`
          : "提交请求已发出但连接中断，服务端结果未知。",
      actionHint:
        "连接中断不代表服务端已回滚。已保留原批次与同一次幂等键，请点击「同键确认提交」核实并获取原结果。",
      detailItems: [],
      recovery: "confirm_same_key",
      stopOldKey: false,
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: true,
    };
  }

  const { code, status } = apiErr;
  const requestId = apiErr.requestId || "";
  const message = apiErr.message || `请求失败（${status}）`;
  const detailItems = extractErrorDetails(apiErr.detail);

  if (status === 401) {
    return {
      code,
      status,
      requestId,
      title: "本机连接已失效 (401)",
      message: "当前工作区会话已过期。",
      actionHint:
        "请从启动器重新连接本机工作区。重新打开后需重新填写。",
      detailItems,
      recovery: "unauthorized",
      stopOldKey: true,
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 403) {
    const isCsrfOrOrigin = code === "CSRF_INVALID" || code === "ORIGIN_REJECTED";
    return {
      code,
      status,
      requestId,
      title: isCsrfOrOrigin ? `安全校验未通过 (${status})` : `请求被拒绝 (${status})`,
      message,
      actionHint: isCsrfOrOrigin
        ? "已保留当前表单内容；请刷新会话令牌或关闭对话框，状态修复后再发起新预览（已阻止原样重复请求）。"
        : "已保留当前表单内容；请先处理权限限制或核对来源后关闭重进，或调整输入发起新预览（已阻止原样重复请求）。",
      detailItems,
      recovery: "keep_form",
      stopOldKey: true,
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 404 && code === "BATCH_NOT_FOUND") {
    return {
      code,
      status,
      requestId,
      title: "批次不存在或已不可访问 (404)",
      message,
      actionHint: "已重置当前批次状态，请重新预览生成新批次。",
      detailItems,
      recovery: "reset_idle_repreview",
      stopOldKey: true,
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 408 && code === "PDF_PARSE_TIMEOUT") {
    return {
      code,
      status,
      requestId,
      title: "PDF 解析超时 (408)",
      message,
      actionHint: "解析超出 3 秒硬期限，请稍后重试预览或精简 PDF 内容。",
      detailItems,
      recovery: "retry_preview",
      stopOldKey: stage === "commit",
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 429 && code === "TOO_MANY_PARSES") {
    return {
      code,
      status,
      requestId,
      title: "解析并发达到上限 (429)",
      message,
      actionHint: "当前解析排队已满，请稍等片刻后再重试预览。",
      detailItems,
      recovery: "retry_preview",
      stopOldKey: stage === "commit",
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 413 && KNOWN_413_CODES.has(code)) {
    return {
      code,
      status,
      requestId,
      title: "内容或解析预算超出上限 (413)",
      message,
      actionHint: "请更换较小文件、拆分内容或缩短文本后重新预览。",
      detailItems,
      recovery: "retry_preview",
      stopOldKey: stage === "commit",
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 415 && KNOWN_415_CODES.has(code)) {
    return {
      code,
      status,
      requestId,
      title: code === "XLSX_FEATURE_UNSUPPORTED" ? "表格特性不受支持 (415)" : "载体格式不受支持 (415)",
      message,
      actionHint:
        code === "XLSX_FEATURE_UNSUPPORTED"
          ? "已返回选择阶段；请另存为纯数据工作表或使用平台模板后重新选择。"
          : "已返回选择阶段；请改用受支持的文件或文本载体。",
      detailItems,
      recovery: "back_to_picking",
      stopOldKey: stage === "commit",
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 400 && KNOWN_400_CODES.has(code)) {
    const isLegacyXls = code === "LEGACY_XLS_UNSUPPORTED";
    const isHtmlForbidden = code === "HTML_CONTENT_FORBIDDEN";
    return {
      code,
      status,
      requestId,
      title: isLegacyXls
        ? "旧版二进制 .xls 文件不受支持 (400)"
        : isHtmlForbidden
          ? "当前模式不支持 HTML 内容 (400)"
          : "输入文件或编码校验未通过 (400)",
      message,
      actionHint: isLegacyXls
        ? "请用 Excel 或 WPS 将该 .xls 文件另存为 .xlsx 后重新上传。"
        : isHtmlForbidden
          ? "请切换为「通用智能识别 (flexible_v1)」或导出标准 .xlsx 模板后重新上传。"
          : "请按下方诊断修正文件或内容后重新预览。",
      detailItems,
      recovery: "retry_preview",
      stopOldKey: stage === "commit",
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 422 && KNOWN_422_CODES.has(code)) {
    return {
      code,
      status,
      requestId,
      title: code === "DUPLICATE_RECORD_KEY" ? "发现重复记录" : "请检查表格内容",
      message,
      actionHint:
        stage === "commit"
          ? "已停止本次提交；请核对输入并重新预览。"
          : "请按提示定位修正数据或列格式后重新预览。",
      detailItems,
      recovery: stage === "commit" ? "restart_repreview" : "retry_preview",
      stopOldKey: stage === "commit",
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
  }

  if (status === 409 && KNOWN_409_CODES.has(code)) {
    switch (code) {
      case "MUTATION_IN_PROGRESS":
        return {
          code,
          status,
          requestId,
          title: "同键提交正在处理中 (409)",
          message,
          actionHint:
            stage === "commit"
              ? "服务端正在处理同一幂等键的提交请求；请保持原批次与同键点击「同键确认提交」查询结果。"
              : "当前处于预览阶段，请重新预览。",
          detailItems,
          recovery: stage === "commit" ? "confirm_same_key" : "retry_preview",
          stopOldKey: false,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
      case "IMPORT_RETRY_LATER":
        return {
          code,
          status,
          requestId,
          title: "并发写锁冲突，请稍后确认 (409)",
          message,
          actionHint:
            stage === "commit"
              ? "服务端写事务遇并发锁；请稍后使用原批次与同一幂等键点击「同键确认提交」。"
              : "请稍后重试预览。",
          detailItems,
          recovery: stage === "commit" ? "confirm_same_key" : "retry_preview",
          stopOldKey: false,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
      case "REVISION_CONFLICT":
        return {
          code,
          status,
          requestId,
          title: "版本冲突，请重新导入 (409)",
          message,
          actionHint: "数据版本与预览基准不一致，已停止本次提交且禁止自动重提；请重新预览获取最新基准后再提交。",
          detailItems,
          recovery: "restart_repreview",
          stopOldKey: true,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
      case "MUTATION_KEY_CONFLICT":
        return {
          code,
          status,
          requestId,
          title: "幂等键与提交内容冲突 (409)",
          message,
          actionHint: "同一幂等键被用于不同提交内容；已停止原请求，请重新预览生成新批次与新键。",
          detailItems,
          recovery: "restart_repreview",
          stopOldKey: true,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
      case "MUTATION_KEY_INVALID":
        return {
          code,
          status,
          requestId,
          title: "幂等键已失效 (409)",
          message,
          actionHint: "旧幂等键已失效，已停止旧键重试；请重新取得有效预览后使用新键提交。",
          detailItems,
          recovery: "restart_repreview",
          stopOldKey: true,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
      case "PREVIEW_HASH_MISMATCH":
      case "SCOPE_MISMATCH":
        return {
          code,
          status,
          requestId,
          title: code === "PREVIEW_HASH_MISMATCH" ? "预览摘要校验不一致 (409)" : "提交范围与预览不一致 (409)",
          message,
          actionHint: "已停止当前提交，请重新预览后再确认提交。",
          detailItems,
          recovery: "restart_repreview",
          stopOldKey: true,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
      case "BATCH_EXPIRED":
      case "BATCH_SUPERSEDED":
      case "BATCH_NOT_EDITABLE":
        return {
          code,
          status,
          requestId,
          title:
            code === "BATCH_EXPIRED"
              ? "预览批次已过期 (409)"
              : code === "BATCH_SUPERSEDED"
                ? "预览批次已被替代 (409)"
                : "批次当前不可编辑或提交 (409)",
          message,
          actionHint: "当前批次已失效并回到初始状态，请重新预览发起新的独立批次。",
          detailItems,
          recovery: "reset_idle_repreview",
          stopOldKey: true,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
      case "BATCH_ALREADY_COMMITTED":
        return {
          code,
          status,
          requestId,
          title: "该批次已完成提交 (409)",
          message,
          actionHint: "该批次已落库提交，请勿重复提交（本次响应未附带 revision，不另作推测展示）。如需新导入请重新预览。",
          detailItems,
          recovery: "already_committed",
          stopOldKey: true,
          autoRetryable: false,
          isUnknownCode: false,
          isNetworkError: false,
        };
    }
  }

  if (status >= 500) {
    const isKnown5xx = code === "PDF_PARSE_FAILED" || code === "INTERNAL_ERROR" || code === "REQUEST_FAILED";
    if (stage === "preview") {
      return {
        code,
        status,
        requestId,
        title: isKnown5xx
          ? `服务端预览失败 (${status})`
          : code
            ? `服务端预览错误：${code} (${status})`
            : `服务端预览失败 (${status})`,
        message,
        actionHint:
          "未收到服务端预览结果，已停止自动重试；请记录错误码与请求编号后人工决定重新发起预览（不可直接提交）。",
        detailItems,
        recovery: "retry_preview",
        stopOldKey: false,
        autoRetryable: false,
        isUnknownCode: !isKnown5xx,
        isNetworkError: false,
      };
    }
    return {
      code,
      status,
      requestId,
      title: isKnown5xx
        ? `服务端提交异常 (${status})`
        : code
          ? `服务端提交异常：${code} (${status})`
          : `服务端提交异常 (${status})`,
      message,
      actionHint:
        "提交结果尚未确认（不代表已回滚），已停止自动重试。已保留原批次与同一次幂等键，可核对信息后手动点击「同键确认提交」。",
      detailItems,
      recovery: "confirm_same_key",
      stopOldKey: false,
      autoRetryable: false,
      isUnknownCode: !isKnown5xx,
      isNetworkError: false,
    };
  }

  // 未知错误码 / 非预期状态：原样展示 code + message + request_id，不猜文案，停止自动重试与旧键
  return {
    code,
    status,
    requestId,
    title: code ? `服务端错误：${code} (${status})` : `服务端错误 (${status})`,
    message,
    actionHint: "服务端返回未列明错误码，已停止自动重试与旧键操作；请核对错误信息后重新开始。",
    detailItems,
    recovery: "unknown_terminal",
    stopOldKey: true,
    autoRetryable: false,
    isUnknownCode: true,
    isNetworkError: false,
  };
}
