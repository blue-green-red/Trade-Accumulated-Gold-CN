export async function requestJSON(
  url,
  { method = "GET", body, signal, headers = {} } = {},
) {
  const response = await fetch(url, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    signal,
    headers: {
      ...(method === "POST"
        ? { "Content-Type": "application/json", "X-Gold-Control": "1" }
        : {}),
      ...headers,
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  if (response.status === 304) return { unchanged: true };
  let value;
  try {
    value = await response.json();
  } catch {
    throw new Error("服务器返回异常，请重试");
  }
  if (!response.ok)
    throw new Error(value.error || `请求失败 HTTP ${response.status}`);
  return { value, etag: response.headers.get("ETag") || "" };
}
