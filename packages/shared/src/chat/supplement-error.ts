const supplementErrorText = {
  "run-ended": "当前没有进行中的任务，无法补充信息",
  auth: "登录已失效或无权限，请检查登录后重试",
  failed: "提交失败，请稍后重试",
} as const;

export type SupplementFailure = keyof typeof supplementErrorText;

export function normalizeSupplementFailure(value: unknown): SupplementFailure {
  return value === "run-ended" || value === "auth" ? value : "failed";
}

export function supplementFailureText(failure: SupplementFailure): string {
  return supplementErrorText[failure];
}

/** Classify HTTP errors without reading or propagating arbitrary response details. */
export class SupplementHttpError extends Error {
  readonly failure: SupplementFailure;

  constructor(status: number) {
    const failure = status === 409 ? "run-ended" : status === 401 || status === 403 ? "auth" : "failed";
    super(supplementFailureText(failure));
    this.failure = failure;
  }
}


export const supplementAckUnknown = "无法确认服务是否已接收此补充；没有重发。";
