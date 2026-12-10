/** Same-origin JSON transport for the product and BPMN editor. */
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public fromApi = true,
  ) {
    super(message);
  }
}
export function errorText(error: unknown): string {
  return error instanceof Error
    ? error.message
    : "Не удалось выполнить действие. Повторите запрос.";
}
export async function request<T = any>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("X-BPMN-Client", "web");
  const response = await fetch("/api" + path, { ...init, headers });
  if (response.status === 204) return null as T;
  const fallback = `API вернул неожиданный ответ (HTTP ${response.status}). Проверьте доступность сервера.`;
  if (!response.headers.get("content-type")?.includes("json")) {
    throw new ApiError(fallback, response.status, false);
  }
  const data = await response.json().catch(() => null);
  if (!data || typeof data !== "object") {
    throw new ApiError(fallback, response.status, false);
  }
  if (!response.ok) {
    throw new ApiError(
      data.detail?.message ||
        (typeof data.detail === "string" ? data.detail : fallback),
      response.status,
    );
  }
  return data;
}
export function api<T = any>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  return request<T>("/v1" + path, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}
