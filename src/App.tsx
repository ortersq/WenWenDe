import React, { useState, useEffect, useCallback } from 'react';
import { MonitorView } from './components/MonitorView';
import { LoginView } from './components/LoginView';
import type {
  ActionName,
  ActionTaskState,
  AuthStateResponse,
  LiveHlResponse,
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

  const refreshAuthState = useCallback(async () => {
    setAuthLoading(true);
    try {
      const res = await fetch('/api/auth/state');
      if (res.ok) {
        const data = (await res.json()) as AuthStateResponse;
        setAuthState(data);
      }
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
    refreshAuthState();
  }, [refreshAuthState]);

  const fetchDashboardData = useCallback(
    async (overrideAddress?: string) => {
      if (!authToken) return;
      setLoading(true);
      setError(null);
      try {
        const headers = { Authorization: `Bearer ${authToken}` };
        const addrQuery = overrideAddress ? `?address=${encodeURIComponent(overrideAddress)}` : '';
        const [statusRes, hlRes, taskRes] = await Promise.all([
          fetch('/api/status', { headers }),
          fetch(`/api/live-hl${addrQuery}`, { headers }),
          fetch('/api/actions/status', { headers }),
        ]);

        if (statusRes.status === 401 || hlRes.status === 401 || taskRes.status === 401) {
          handleLogout();
          return;
        }

        if (!statusRes.ok) {
          throw new Error(`无法读取 /api/status (${statusRes.status})`);
        }

        const statusData = (await statusRes.json()) as ServerStatusResponse;
        setStatus(statusData);

        if (hlRes.ok) {
          const hlData = (await hlRes.json()) as LiveHlResponse;
          setLiveHl(hlData);
        } else {
          const errBody = (await hlRes.json().catch(() => null)) as LiveHlResponse | null;
          setLiveHl(errBody || { configured: true, error: `Hyperliquid 接口返回 ${hlRes.status}` });
        }

        if (taskRes.ok) {
          const taskData = (await taskRes.json()) as { task: ActionTaskState | null };
          setActionTask(taskData.task);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : '读取服务器状态失败');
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
        const res = await fetch(`/api/market-trend?coin=${encodeURIComponent(coin)}&range=${encodeURIComponent(range)}`, {
          headers: { Authorization: `Bearer ${authToken}` },
        });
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
      } catch {
        setTrendError('无法读取 BTC / ETH 历史走势数据');
      } finally {
        setTrendLoading(false);
      }
    },
    [authToken, handleLogout],
  );

  useEffect(() => {
    if (!authToken) return;
    fetchDashboardData();
    const timer = setInterval(() => {
      fetchDashboardData(customHlAddress.trim() || undefined);
    }, 30000);
    return () => clearInterval(timer);
  }, [authToken, fetchDashboardData, customHlAddress]);

  useEffect(() => {
    if (!authToken) return;
    fetchMarketTrend(trendCoin, trendRange);
  }, [authToken, trendCoin, trendRange, fetchMarketTrend]);

  // 当一键操作任务处于 running 状态时，每 1.5 秒拉取最新日志并在结束时自动刷新总览
  useEffect(() => {
    if (!authToken || actionTask?.status !== 'running') return;
    const poller = setInterval(async () => {
      try {
        const res = await fetch('/api/actions/status', {
          headers: { Authorization: `Bearer ${authToken}` },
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
            fetchDashboardData(customHlAddress.trim() || undefined);
          }
        }
      } catch {
        // Ignore transient polling failures
      }
    }, 1500);
    return () => clearInterval(poller);
  }, [authToken, actionTask?.status, fetchDashboardData, customHlAddress, handleLogout]);

  const handleLookupHl = (addr: string) => {
    setCustomHlAddress(addr);
    fetchDashboardData(addr);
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
            <a href="#actions" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              策略操作
            </a>
            <a href="#market-trend" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              趋势查询
            </a>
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
              fetchDashboardData(customHlAddress.trim() || undefined);
              fetchMarketTrend(trendCoin, trendRange);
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
          onRefresh={() => fetchDashboardData(customHlAddress.trim() || undefined)}
          onLogout={handleLogout}
          actionTask={actionTask}
          actionSubmitting={actionSubmitting}
          actionError={actionError}
          onClearActionError={() => setActionError(null)}
          onTriggerAction={handleTriggerAction}
          trendCoin={trendCoin}
          trendRange={trendRange}
          marketTrend={marketTrend}
          trendLoading={trendLoading}
          trendError={trendError}
          onTrendCoinChange={setTrendCoin}
          onTrendRangeChange={setTrendRange}
          onRefreshTrend={() => fetchMarketTrend(trendCoin, trendRange)}
        />
      </main>

      <footer className="border-t border-slate-800 py-5 px-4 text-center text-xs text-slate-500">
        WenWenDe Arbitrum Uniswap V3 &amp; Hyperliquid 私密监控与一键调度终端
      </footer>
    </div>
  );
}
