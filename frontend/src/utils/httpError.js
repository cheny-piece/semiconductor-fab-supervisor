/**
 * Extract a concise human-readable error message from a JSON payload or text body,
 * including FastAPI/Pydantic 422 validation error arrays, preventing raw JSON strings
 * from leaking into UI alert banners.
 */
const VALIDATION_FIELD_ZH = {
  instruction: "排程约束指令",
  expected_version: "工单版本号",
  reviewer_note: "复核备注",
  reject_category: "驳回分类",
  decision: "审批结论",
  scenario_id: "场景编号",
  question: "排障提问",
  template_id: "故障模板",
  alpha: "异常强度 alpha",
  affected_lot_count: "受影响批次数",
  seed: "随机种子",
  wip_scenario_id: "负载档位",
  quarantined_chamber: "停机腔室",
  down_duration_min: "停机时长",
  extra_constraints: "附加约束",
  z_threshold: "Z 阈值",
  ref_window: "滑窗基线",
  l2_threshold: "RMS L2 阈值",
  top3_threshold: "Top3 RMS 阈值",
};

function formatValidationEntry(item) {
  if (typeof item === "string" && item.trim()) return item.trim();
  if (!item || typeof item !== "object") return "";
  const msg =
    (typeof item.msg === "string" && item.msg.trim()) ||
    (typeof item.reason === "string" && item.reason.trim()) ||
    (typeof item.message === "string" && item.message.trim()) ||
    "";
  const locArr = Array.isArray(item.loc)
    ? item.loc
        .map((seg) => String(seg))
        .filter((seg) => seg && seg !== "body" && seg !== "query" && seg !== "path")
    : [];
  const fieldKey = locArr.length > 0 ? locArr[locArr.length - 1] : "";
  const fieldLabel = fieldKey ? VALIDATION_FIELD_ZH[fieldKey] || locArr.join(".") : "";
  if (fieldLabel && msg) return `${fieldLabel}：${msg}`;
  if (msg) return msg;
  if (fieldLabel) return `${fieldLabel} 参数格式不合法`;
  return "";
}

export function formatValidationErrorList(arr) {
  if (!Array.isArray(arr) || arr.length === 0) return "";
  const parts = [];
  for (const item of arr) {
    const formatted = formatValidationEntry(item);
    if (formatted && !parts.includes(formatted)) {
      parts.push(formatted);
    }
    if (parts.length >= 3) break;
  }
  if (parts.length === 0) return "";
  const suffix = arr.length > parts.length ? `（另有 ${arr.length - parts.length} 项校验错误）` : "";
  return `请求参数校验未通过：${parts.join("；")}${suffix}`;
}

export function extractErrorMessage(payload, status = 500) {
  const fallback = status ? `HTTP ${status}` : "请求失败";
  if (payload == null) return fallback;

  let obj = payload;
  if (typeof payload === "string") {
    const trimmed = payload.trim();
    if (!trimmed) return fallback;
    if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
      try {
        obj = JSON.parse(trimmed);
      } catch {
        return trimmed;
      }
    } else {
      return trimmed;
    }
  }

  if (Array.isArray(obj)) {
    return formatValidationErrorList(obj) || fallback;
  }

  if (typeof obj === "object") {
    if (typeof obj.detail === "string" && obj.detail.trim()) return obj.detail.trim();
    if (Array.isArray(obj.detail)) {
      return formatValidationErrorList(obj.detail) || fallback;
    }
    if (obj.detail && typeof obj.detail === "object") {
      if (typeof obj.detail.reason === "string" && obj.detail.reason.trim()) {
        return obj.detail.reason.trim();
      }
      if (typeof obj.detail.message === "string" && obj.detail.message.trim()) {
        return obj.detail.message.trim();
      }
      if (typeof obj.detail.error === "string" && obj.detail.error.trim()) {
        return obj.detail.error.trim();
      }
    }
    if (typeof obj.reason === "string" && obj.reason.trim()) return obj.reason.trim();
    if (typeof obj.message === "string" && obj.message.trim()) return obj.message.trim();
    if (typeof obj.error === "string" && obj.error.trim()) return obj.error.trim();
    return fallback;
  }

  return fallback;
}

export async function readHttpError(resp) {
  if (!resp) return "请求失败";
  try {
    const raw = await resp.text();
    return extractErrorMessage(raw, resp.status);
  } catch {
    return resp.status ? `HTTP ${resp.status}` : "请求失败";
  }
}
