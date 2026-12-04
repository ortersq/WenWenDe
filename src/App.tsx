import React, { useState, useEffect, useCallback } from 'react';
import { MonitorView } from './components/MonitorView';
import type { LiveHlResponse, ServerStatusResponse } from './types/terminal';

export default function App() {
  const [status, setStatus] = useState<ServerStatusResponse | null>(null);
  const [liveHl, setLiveHl] = useState<LiveHlResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [customHlAddress, setCustomHlAddress] = useState<string>('');

  const fetchDashboardData = useCallback(async (overrideAddress?: string) => {
    setLoading(true);
    setError(null);
    try {
      const addrQuery = overrideAddress ? `?address=${encodeURIComponent(overrideAddress)}` : '';
      const [statusRes, hlRes] = await Promise.all([
        fetch('/api/status'),
        fetch(`/api/live-hl${addrQuery}`),
      ]);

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
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取服务器状态失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchDashboardData();
    const timer = setInterval(() => {
      fetchDashboardData(customHlAddress.trim() || undefined);
    }, 30000);
    return () => clearInterval(timer);
  }, [fetchDashboardData, customHlAddress]);

  const handleLookupHl = (addr: string) => {
    setCustomHlAddress(addr);
    fetchDashboardData(addr);
  };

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
            <a href="#pnl" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              盈亏明细
            </a>
            <a href="#logs" className="hover:text-emerald-400 transition-colors whitespace-nowrap shrink-0">
              运行日志
            </a>
          </nav>

          <button
            type="button"
            onClick={() => fetchDashboardData(customHlAddress.trim() || undefined)}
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
        />
      </main>

      <footer className="border-t border-slate-800 py-5 px-4 text-center text-xs text-slate-500">
        WenWenDe Arbitrum Uniswap V3 &amp; Hyperliquid 只读监控与盈亏终端
      </footer>
    </div>
  );
}
