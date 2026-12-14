import React, { useState, useEffect, useCallback, useRef } from 'react';
import { MonitorView } from './components/MonitorView';
import { LoginView } from './components/LoginView';
import { fetchWithNetworkRetry, formatNetworkErrorMessage } from './utils/network';
import type {
  ActionName,
  ActionTaskState,
  AuthStateResponse,
  DeployGridPayload,
  DeployGridResponse,
  FullDeployRestartResponse,
  GridProfileUpdatePayload,
  GridProfileUpdateResponse,
  LiveHlResponse,
  LogDiagnosticsReport,
  LpProfileUpdatePayload,
  LpProfileUpdateResponse,
  MarketCoin,
  MarketRange,
  MarketTrendResponse,
  ServerStatusResponse,
} from './types/terminal';

export default function App() {
  const [authState, setAuthState] = useState<AuthStateResponse | null>(null);
  const [authLoading, setAuthLoading] = useState<boolean>(true);
  const [authToken, setAuthToken] = useState<string | null>(null);

  const [status, setStatus] = useState<ServerStatusResponse | null>(null);
  const [liveHl, setLiveHl] = useState<LiveHlResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [customHlAddress, setCustomHlAddress] = useState<string>('');

  const [actionTask, setActionTask] = useState<ActionTaskState | null>(null);
  const [actionSubmitting, setActionSubmitting] = useState<boolean>(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const [trendCoin, setTrendCoin] = useState<MarketCoin>('ETH');
  const [trendRange, setTrendRange] = useState<MarketRange>('7d');
  const [marketTrend, setMarketTrend] = useState<MarketTrendResponse | null>(null);
  const [trendLoading, setTrendLoading] = useState<boolean>(false);
  const [trendError, setTrendError] = useState<string | null>(null);

  const [diagDays, setDiagDays] = useState<3 | 7 | 14>(7);
  const [customDiagnostics, setCustomDiagnostics] = useState<LogDiagnosticsReport | null>(null);
  const [diagLoading, setDiagLoading] = useState<boolean>(false);
  const [diagError, setDiagError] = useState<string | null>(null);

  const customHlAddressRef = useRef<string>('');
  customHlAddressRef.current = customHlAddress;
  const diagDaysRef = useRef<3 | 7 | 14>(7);
  diagDaysRef.current = diagDays;
  const hasLoadedStatusRef = useRef<boolean>(false);
  const statusFailureStreakRef = useRef<number>(0);

  const refreshAuthState = useCallback(async () => {
    setAuthLoading(true);
    try {
      const res = await fetchWithNetworkRetry('/api/auth/state', { timeoutMs: 8000, retries: 2 });
      if (res.ok) {
        const data = (await res.json()) as AuthStateResponse;
        setAuthState(data);
      }
    } catch {
      // LoginView handles null authState cleanly without crashing
    } finally {
      setAuthLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshAuthState();
  }, [refreshAuthState]);

  const handleLogout = useCallback(() => {
    setAuthToken(null);
    setStatus(null);
    setLiveHl(null);
    setActionTask(null);
    setMarketTrend(null);
    setCustomDiagnostics(null);
    setDiagError(null);
    hasLoadedStatusRef.current = false;
    statusFailureStreakRef.current = 0;
    refreshAuthState();
  }, [refreshAuthState]);

  const fetchDashboardData = useCallback(
    async (overrideAddress?: string, options: { isManual?: boolean } = {}) => {
      if (!authToken) return;
      const isManual = Boolean(options.isManual);
      if (isManual || !hasLoadedStatusRef.current) {
        setLoading(true);
      }

      try {
        const headers = { Authorization: `Bearer ${authToken}` };
        const addrToQuery = (overrideAddress ?? customHlAddressRef.current).trim();
        const addrQuery = addrToQuery ? `?address=${encodeURIComponent(addrToQuery)}` : '';

        const [statusSettled, hlSettled, taskSettled] = await Promise.allSettled([
          fetchWithNetworkRetry('/api/status', { headers, timeoutMs: 10000, retries: 1 }),
          fetchWithNetworkRetry(`/api/live-hl${addrQuery}`, { headers, timeoutMs: 12000, retries: 1 }),
          fetchWithNetworkRetry('/api/actions/status', { headers, timeoutMs: 8000, retries: 1 }),
        ]);

        const responses = [statusSettled, hlSettled, taskSettled]
          .filter((r): r is PromiseFulfilledResult<Response> => r.status === 'fulfilled')
          .map((r) => r.value);

        if (responses.some((r) => r.status === 401)) {
          handleLogout();
          return;
        }

        // 1) 主状态接口（独立容错，不被外部 HL 接口拖累）
        if (statusSettled.status === 'fulfilled' && statusSettled.value.ok) {
          const statusData = (await statusSettled.value.json()) as ServerStatusResponse;
          setStatus(statusData);
          if (diagDaysRef.current === 7) {
            setCustomDiagnostics(null);
            setDiagError(null);
          }
          hasLoadedStatusRef.current = true;
          statusFailureStreakRef.current = 0;
          setError(null);
        } else {
          statusFailureStreakRef.current += 1;
          const errDetail =
            statusSettled.status === 'rejected'
              ? formatNetworkErrorMessage(statusSettled.reason)
              : `无法读取 /api/status (${statusSettled.value.status})`;
          // 若已有历史数据且为后台自动轮询的首次偶发波动，先静默等待下次自动重连
          if (isManual || !hasLoadedStatusRef.current || statusFailureStreakRef.current >= 2) {
            setError(errDetail);
          }
        }

        // 2) Hyperliquid 只读核验（独立处理，即使偶发超时也不触发顶部状态报错）
        if (hlSettled.status === 'fulfilled') {
          const hlRes = hlSettled.value;
          if (hlRes.ok) {
            const hlData = (await hlRes.json()) as LiveHlResponse;
            setLiveHl(hlData);
          } else {
            const errBody = (await hlRes.json().catch(() => null)) as LiveHlResponse | null;
            setLiveHl(errBody || { configured: true, error: `Hyperliquid 接口返回 ${hlRes.status}` });
          }
        } else {
          setLiveHl((prev) =>
            prev?.configured
              ? prev
              : { configured: true, error: formatNetworkErrorMessage(hlSettled.reason, 'Hyperliquid 查询暂时超时') },
          );
        }

        // 3) 一键任务状态
        if (taskSettled.status === 'fulfilled' && taskSettled.value.ok) {
          const taskData = (await taskSettled.value.json()) as { task: ActionTaskState | null };
          setActionTask(taskData.task);
        }
      } catch (err) {
        statusFailureStreakRef.current += 1;
        if (isManual || !hasLoadedStatusRef.current || statusFailureStreakRef.current >= 2) {
          setError(formatNetworkErrorMessage(err));
        }
      } finally {
        setLoading(false);
      }
    },
    [authToken, handleLogout],
  );

  const fetchMarketTrend = useCallback(
    async (coin: MarketCoin, range: MarketRange) => {
      if (!authToken) return;
      setTrendLoading(true);
      setTrendError(null);
      try {
        const res = await fetchWithNetworkRetry(
          `/api/market-trend?coin=${encodeURIComponent(coin)}&range=${encodeURIComponent(range)}`,
          {
            headers: { Authorization: `Bearer ${authToken}` },
            timeoutMs: 13000,
            retries: 1,
          },
        );
        if (res.status === 401) {
          handleLogout();
          return;
        }
        const payload = (await res.json().catch(() => null)) as (MarketTrendResponse & { error?: string }) | null;
        if (!res.ok || !payload || !Array.isArray(payload.candles)) {
          setTrendError(payload?.error || `行情接口返回 ${res.status}`);
          return;
        }
        setMarketTrend(payload);
      } catch (err) {
        setTrendError(formatNetworkErrorMessage(err, '无法读取 BTC / ETH 历史走势数据'));
      } finally {
        setTrendLoading(false);
      }
    },
    [authToken, handleLogout],
  );

  const fetchLogDiagnostics = useCallback(
    async (days: 3 | 7 | 14) => {
      if (!authToken) return;
      setDiagLoading(true);
      setDiagError(null);
      try {
        const res = await fetchWithNetworkRetry(
          `/api/diagnostics/logs?days=${encodeURIComponent(String(days))}`,
          {
            headers: { Authorization: `Bearer ${authToken}` },
            timeoutMs: 12000,
            retries: 1,
          },
        );
        if (res.status === 401) {
          handleLogout();
          return;
        }
        const payload = (await res.json().catch(() => null)) as
          | (LogDiagnosticsReport & { error?: string })
          | null;
        if (!res.ok || !payload || !payload.summary) {
          setDiagError(payload?.error || `日志诊断接口返回 ${res.status}`);
          return;
        }
        setCustomDiagnostics(payload);
      } catch (err) {
        setDiagError(formatNetworkErrorMessage(err, '无法读取后端日志诊断报告'));
      } finally {
        setDiagLoading(false);
      }
    },
    [authToken, handleLogout],
  );

  const handleSelectDiagDays = useCallback(
    (days: 3 | 7 | 14) => {
      setDiagDays(days);
      fetchLogDiagnostics(days);
    },
    [fetchLogDiagnostics],
  );

  const isGridMode = status?.botState?.strategy_mode === 'hl_grid' || status?.config?.strategyMode === 'hl_grid';
  const gridPollMs = Math.max(5000, (status?.config?.gridPollSeconds ?? 10) * 1000);
  const lpPollMs = Math.max(10000, (status?.config?.pollIntervalSeconds ?? 30) * 1000);
  const pollIntervalMs = isGridMode ? gridPollMs : lpPollMs;

  useEffect(() => {
    if (!authToken) return;
    fetchDashboardData();
    const timer = setInterval(() => {
      if (typeof document === 'undefined' || document.visibilityState === 'visible') {
        fetchDashboardData();
      }
    }, pollIntervalMs);

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        fetchDashboardData();
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);

    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, [authToken, fetchDashboardData, pollIntervalMs]);

  useEffect(() => {
    if (!authToken) return;
    fetchMarketTrend(trendCoin, trendRange);
  }, [authToken, trendCoin, trendRange, fetchMarketTrend]);

  // 当一键操作任务处于 running 状态时，每 1.5 秒拉取最新日志并在结束时自动刷新总览
  useEffect(() => {
    if (!authToken || actionTask?.status !== 'running') return;
    const poller = setInterval(async () => {
      try {
        const res = await fetchWithNetworkRetry('/api/actions/status', {
          headers: { Authorization: `Bearer ${authToken}` },
          timeoutMs: 8000,
          retries: 0,
        });
        if (res.status === 401) {
          handleLogout();
          return;
        }
        if (!res.ok) return;
        const data = (await res.json()) as { task: ActionTaskState | null };
        if (data.task) {
          setActionTask(data.task);
          if (data.task.status !== 'running') {
            fetchDashboardData();
          }
        }
      } catch {
        // Ignore transient polling failures
      }
    }, 1500);
    return () => clearInterval(poller);
  }, [authToken, actionTask?.status, fetchDashboardData, handleLogout]);

  const handleLookupHl = (addr: string) => {
    setCustomHlAddress(addr);
    fetchDashboardData(addr, { isManual: true });
  };

  const handleTriggerAction = async (action: ActionName) => {
    if (!authToken) return;
    setActionSubmitting(true);
    setActionError(null);
    try {
      const res = await fetch('/api/actions/run', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${authToken}`,
        },
        body: JSON.stringify({ action }),
      });

      if (res.status === 401) {
        handleLogout();
        return;
      }

      const data = (await res.json().catch(() => null)) as { task?: ActionTaskState; error?: string } | null;
      if (!res.ok || !data?.task) {
        setActionError(data?.error || `触发操作失败 (${res.status})`);
        return;
      }
      setActionTask(data.task);
    } catch {
      setActionError('无法连接后端执行服务');
    } finally {
      setActionSubmitting(false);
    }
  };

  const handleUpdateLpProfile = useCallback(
    async (payload: LpProfileUpdatePayload): Promise<LpProfileUpdateResponse> => {
      if (!authToken) {
        throw new Error('请先登录后再修改策略配置');
      }
      const res = await fetch('/api/config/lp-profile', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${authToken}`,
        },
        body: JSON.stringify(payload),
      });
      if (res.status === 401) {
        handleLogout();
        throw new Error('登录已过期，请重新登录');
      }
      const data = (await res.json().catch(() => null)) as
        | (LpProfileUpdateResponse & { error?: string })
        | null;
      if (!res.ok || !data?.ok) {
        throw new Error(data?.error || `保存策略配置失败 (${res.status})`);
      }
      await fetchDashboardData(undefined, { isManual: true });
      return data;
    },
    [authToken, fetchDashboardData, handleLogout],
  );

  const handleFullDeployAndRestart = useCallback(
    async (payload: LpProfileUpdatePayload): Promise<FullDeployRestartResponse> => {
      if (!authToken) {
        throw new Error('请先登录后再执行一键全面部署并重启');
      }
      setActionSubmitting(true);
      setActionError(null);
      try {
        const res = await fetch('/api/actions/full-deploy-restart', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${authToken}`,
          },
          body: JSON.stringify(payload),
        });
        if (res.status === 401) {
          handleLogout();
          throw new Error('登录已过期，请重新登录');
        }
        const data = (await res.json().catch(() => null)) as
          | (FullDeployRestartResponse & { error?: string })
          | null;
        if (!res.ok || !data?.task) {
          const msg = data?.error || `触发一键全面部署失败 (${res.status})`;
          setActionError(msg);
          throw new Error(msg);
        }
        setActionTask(data.task);
        await fetchDashboardData(undefined, { isManual: true });
        return data;
      } catch (err) {
        if (err instanceof Error && err.message) {
          setActionError(err.message);
          throw err;
        }
        const fallbackMsg = '无法连接后端执行服务';
        setActionError(fallbackMsg);
        throw new Error(fallbackMsg);
      } finally {
        setActionSubmitting(false);
      }
    },
    [authToken, fetchDashboardData, handleLogout],
  );

  const handleUpdateGridProfile = useCallback(
    async (payload: GridProfileUpdatePayload): Promise<GridProfileUpdateResponse> => {
      if (!authToken) {
        throw new Error('请先登录后再修改网格风控参数');
      }
      const res = await fetch('/api/config/grid-profile', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${authToken}`,
        },
        body: JSON.stringify(payload),
      });
      if (res.status === 401) {
        handleLogout();
        throw new Error('登录已过期，请重新登录');
      }
      const data = (await res.json().catch(() => null)) as
        | (GridProfileUpdateResponse & { error?: string })
        | null;
      if (!res.ok || !data?.ok) {
        throw new Error(data?.error || `保存网格参数失败 (${res.status})`);
      }
      await fetchDashboardData(undefined, { isManual: true });
      return data;
    },
    [authToken, fetchDashboardData, handleLogout],
  );

  const handleDeployGrid = useCallback(
    async (payload: DeployGridPayload): Promise<DeployGridResponse> => {
      if (!authToken) {
        throw new Error('请先登录后再执行纯 Maker 动态网格部署');
      }
      setActionSubmitting(true);
      setActionError(null);
      try {
        const res = await fetch('/api/actions/deploy-grid', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${authToken}`,
          },
          body: JSON.stringify(payload),
        });
        if (res.status === 401) {
          handleLogout();
          throw new Error('登录已过期，请重新登录');
        }
        const data = (await res.json().catch(() => null)) as
          | (DeployGridResponse & { error?: string })
          | null;
        if (!res.ok || !data?.task) {
          const msg = data?.error || `触发网格部署失败 (${res.status})`;
          setActionError(msg);
          throw new Error(msg);
        }
        setActionTask(data.task);
        await fetchDashboardData(undefined, { isManual: true });
        return data;
      } catch (err) {
        if (err instanceof Error && err.message) {
          setActionError(err.message);
          throw err;
        }
        const fallbackMsg = '无法连接后端执行服务';
        setActionError(fallbackMsg);
        throw new Error(fallbackMsg);
      } finally {
        setActionSubmitting(false);
      }
    },
    [authToken, fetchDashboardData, handleLogout],
  );

  const triggerAuthenticatedDownload = useCallback(
    async (endpoint: string, fallbackFilename: string): Promise<{ filename: string; sizeBytes: number }> => {
      if (!authToken) {
        throw new Error('请先登录后再导出诊断文件');
      }
      const res = await fetchWithNetworkRetry(endpoint, {
        headers: { Authorization: `Bearer ${authToken}` },
        timeoutMs: 15000,
        retries: 1,
      });
      if (res.status === 401) {
        handleLogout();
        throw new Error('登录已过期，请重新登录');
      }
      if (!res.ok) {
        const errJson = (await res.json().catch(() => null)) as { error?: string } | null;
        throw new Error(errJson?.error || `导出失败 (${res.status})`);
      }

      const disposition = res.headers.get('content-disposition') || '';
      const nameMatch = /filename="?([^";]+)"?/i.exec(disposition);
      const filename = nameMatch ? nameMatch[1] : fallbackFilename;

      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = filename;
      anchor.style.display = 'none';
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      return { filename, sizeBytes: blob.size };
    },
    [authToken, handleLogout],
  );

  const handleDownloadDiagnostics = useCallback(
    () => triggerAuthenticatedDownload('/api/diagnostics/bundle', 'wenwende-diagnostics.txt'),
    [triggerAuthenticatedDownload],
  );

  const handleDownloadLogPart = useCallback(
    (part: number) =>
      triggerAuthenticatedDownload(`/api/diagnostics/log-part?part=${encodeURIComponent(String(part))}`, `wenwende-bot-log-part-${part}.txt`),
    [triggerAuthenticatedDownload],
  );

  if (!authToken) {
    return (
      <LoginView
        authState={authState}
        authLoading={authLoading}
        onAuthenticated={(token) => setAuthToken(token)}
      />
    );
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      {/* 严格三段式顶部栏：品牌词 - 监控面板锚点 - 主操作 */}
      <header className="border-b border-slate-800 bg-slate-950/95 backdrop-blur sticky top-0 z-40">
        <div className="max-w-[1440px] mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-8">
          <a
            href="#overview"
            className="text-base sm:text-lg font-bold tracking-tight text-slate-50 whitespace-nowrap shrink-0"
          >
            WenWenDe 监控终端
          </a>

          <nav aria-label="页面导航" className="hidden sm:flex items-center gap-6 text-sm font-medium text-slate-300">
            <a href="#overview" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              监控总览
            </a>
            {isGridMode && (
              <a href="#grid-monitor" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
                网格矩阵
              </a>
            )}
            <a href="#actions" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              策略操作
            </a>
            {!isGridMode && (
              <a href="#market-trend" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
                趋势查询
              </a>
            )}
            <a href="#pnl" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              盈亏明细
            </a>
            <a href="#logs" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              运行日志
            </a>
          </nav>

          <button
            type="button"
            onClick={() => {
              fetchDashboardData(customHlAddress.trim() || undefined, { isManual: true });
              if (!isGridMode) {
                fetchMarketTrend(trendCoin, trendRange);
              }
            }}
            disabled={loading}
            className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold transition-colors whitespace-nowrap shrink-0 disabled:opacity-50"
          >
            {loading ? '刷新中...' : '刷新实时状态'}
          </button>
        </div>
      </header>

      <main className="max-w-[1440px] w-full mx-auto px-4 sm:px-6 py-8 flex-grow">
        <MonitorView
          status={status}
          liveHl={liveHl}
          loading={loading}
          error={error}
          customHlAddress={customHlAddress}
          onCustomHlAddressChange={setCustomHlAddress}
          onLookupHl={handleLookupHl}
          onRefresh={() => fetchDashboardData(customHlAddress.trim() || undefined, { isManual: true })}
          onLogout={handleLogout}
          actionTask={actionTask}
          actionSubmitting={actionSubmitting}
          actionError={actionError}
          onClearActionError={() => setActionError(null)}
          onTriggerAction={handleTriggerAction}
          onUpdateLpProfile={handleUpdateLpProfile}
          onFullDeployAndRestart={handleFullDeployAndRestart}
          onUpdateGridProfile={handleUpdateGridProfile}
          onDeployGrid={handleDeployGrid}
          trendCoin={trendCoin}
          trendRange={trendRange}
          marketTrend={marketTrend}
          trendLoading={trendLoading}
          trendError={trendError}
          onTrendCoinChange={setTrendCoin}
          onTrendRangeChange={setTrendRange}
          onRefreshTrend={() => fetchMarketTrend(trendCoin, trendRange)}
          onDownloadDiagnostics={handleDownloadDiagnostics}
          onDownloadLogPart={handleDownloadLogPart}
          logDiagnostics={
            customDiagnostics && customDiagnostics.summary.days === diagDays
              ? customDiagnostics
              : diagDays === 7
                ? status?.logDiagnostics ?? null
                : customDiagnostics ?? status?.logDiagnostics ?? null
          }
          diagDays={diagDays}
          diagLoading={diagLoading}
          diagError={diagError}
          onSelectDiagDays={handleSelectDiagDays}
        />
      </main>

      <footer className="border-t border-slate-800 py-5 px-4 text-center text-xs text-slate-500">
        {isGridMode
          ? 'WenWenDe Hyperliquid 纯 Maker 动态双币网格与 Arbitrum 资金自动协同终端'
          : 'WenWenDe Arbitrum Uniswap V3 & Hyperliquid 私密监控与一键调度终端'}
      </footer>
    </div>
  );
}
