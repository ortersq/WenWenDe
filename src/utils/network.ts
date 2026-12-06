export interface ResilientFetchOptions extends RequestInit {
  timeoutMs?: number;
  retries?: number;
  retryDelayMs?: number;
}

export async function fetchWithNetworkRetry(
  input: RequestInfo | URL,
  options: ResilientFetchOptions = {},
  fetchImpl: typeof fetch = fetch,
): Promise<Response> {
  const { timeoutMs = 12000, retries = 1, retryDelayMs = 550, signal: externalSignal, ...init } = options;

  let lastError: unknown = null;
  let lastResponse: Response | null = null;

  for (let attempt = 0; attempt <= retries; attempt += 1) {
    if (externalSignal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }

    const controller = new AbortController();
    const onExternalAbort = () => controller.abort();
    externalSignal?.addEventListener('abort', onExternalAbort, { once: true });

    const timer = setTimeout(() => controller.abort(), timeoutMs);

    try {
      const res = await fetchImpl(input, { ...init, signal: controller.signal });
      clearTimeout(timer);
      externalSignal?.removeEventListener('abort', onExternalAbort);

      if (res.status !== 502 && res.status !== 503 && res.status !== 504) {
        return res;
      }
      lastResponse = res;
    } catch (err) {
      clearTimeout(timer);
      externalSignal?.removeEventListener('abort', onExternalAbort);
      if (externalSignal?.aborted) {
        throw err;
      }
      lastError = err;
    }

    if (attempt < retries) {
      await new Promise((resolve) => setTimeout(resolve, retryDelayMs));
    }
  }

  if (lastResponse) return lastResponse;
  throw lastError instanceof Error ? lastError : new Error('Failed to fetch');
}

export function formatNetworkErrorMessage(err: unknown, fallback = '读取服务器状态失败'): string {
  const msg = err instanceof Error ? err.message : typeof err === 'string' ? err : '';
  const lower = msg.toLowerCase();
  if (
    lower.includes('failed to fetch') ||
    lower.includes('networkerror') ||
    lower.includes('load failed') ||
    lower.includes('network request failed') ||
    (err instanceof Error && err.name === 'AbortError')
  ) {
    return '网页与服务器连接临时中断（网络波动或休眠恢复中，不影响服务器 24 小时机器人继续运行），稍后将自动恢复';
  }
  return msg || fallback;
}
