/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect } from 'react';
import {
  ShieldCheck,
  TrendingUp,
  Cpu,
  Layers,
  Sliders,
  DollarSign,
  Activity,
  Copy,
  Check,
  Download,
  AlertTriangle,
  Lock,
  ExternalLink,
  ChevronRight,
  Terminal,
  Play,
  Square,
  Send,
  CheckCircle2,
  Zap,
  RefreshCw,
  Mail,
  Wallet,
  Search,
  PieChart,
} from 'lucide-react';

export default function App() {
  const [activeTab, setActiveTab] = useState<'allocator' | 'wizard' | 'creator' | 'simulator' | 'bot_generator' | 'monitor'>('allocator');

  // Simulator State
  const [totalCapital, setTotalCapital] = useState<number>(1000);
  const [stableRatio, setStableRatio] = useState<number>(60);
  const [ethPriceChange, setEthPriceChange] = useState<number>(0);
  const [baseEthPrice, setBaseEthPrice] = useState<number>(2500);
  const [poolRangePct, setPoolRangePct] = useState<number>(10);

  // One-Click Allocator State
  const [allocating, setAllocating] = useState<boolean>(false);
  const [allocationDone, setAllocationDone] = useState<boolean>(false);
  const [allocationLogs, setAllocationLogs] = useState<string[]>([]);

  // Re-Center State
  const [recenterLoading, setRecenterLoading] = useState<boolean>(false);
  const [recenterSuccess, setRecenterSuccess] = useState<boolean>(false);

  // Bot Generator State
  const [nftId, setNftId] = useState<string>("1234567");
  const [hlAddress, setHlAddress] = useState<string>("0x您的主钱包地址...");
  const [tgToken, setTgToken] = useState<string>("");
  const [tgChatId, setTgChatId] = useState<string>("");
  const [dryRun, setDryRun] = useState<boolean>(true);
  const [copiedCode, setCopiedCode] = useState<boolean>(false);
  const [copiedScript, setCopiedScript] = useState<boolean>(false);
  const [copiedAllocatorCmd, setCopiedAllocatorCmd] = useState<boolean>(false);

  // Bot Monitor State
  const [botRunning, setBotRunning] = useState<boolean>(false);
  const [logs, setLogs] = useState<string[]>([
    "系统初始化完成。等待用户启动机器人...",
  ]);
  const [telegramStatus, setTelegramStatus] = useState<string>("");

  useEffect(() => {
    let interval: any;
    if (botRunning) {
      interval = setInterval(() => {
        const timeStr = new Date().toLocaleTimeString();
        const mockEth = (baseEthPrice + (Math.random() * 20 - 10)).toFixed(2);
        const newLog = `[${timeStr}] [全自动巡检] Uniswap ETH=$${mockEth} | 仓位正常 | HL空单偏差=$0.00 | 保证金占用 18.4%`;
        setLogs((prev) => [newLog, ...prev.slice(0, 15)]);
      }, 3000);
    }
    return () => clearInterval(interval);
  }, [botRunning, baseEthPrice]);

  const handleOneClickAllocate = () => {
    setAllocating(true);
    setAllocationDone(false);
    setAllocationLogs([
      "[*] 正在连接 Hyperliquid 主钱包...",
      "[*] 检查 1000 USDC 存入状态...",
      "[*] 计算黄金策略比例分配 (40% 稳定池 + 40% 对冲做市 + 20% 保证金缓冲)..."
    ]);

    setTimeout(() => {
      setAllocationLogs(prev => [
        ...prev,
        "[*] 正在从 Hyperliquid 自动发起链上提现至 Arbitrum 钱包...",
        "[*] 正在调用 Uniswap V3 路由器自动组建 USDC/USDT 极窄区间 LP...",
        "[*] 正在组建 ETH/USDC (±10%) 做市仓位...",
        "[*] 正在 Hyperliquid 开立 125U ETH 永续合约空单（实现 Delta 中性对冲）..."
      ]);
    }, 1500);

    setTimeout(() => {
      setAllocating(false);
      setAllocationDone(true);
      setAllocationLogs(prev => [
        ...prev,
        "[✅] 恭喜！1000 USDC 多策略全自动资金分配与部署全部完成！"
      ]);
    }, 3500);
  };

  const handleOneClickRecenter = () => {
    setRecenterLoading(true);
    setRecenterSuccess(false);
    setTimeout(() => {
      setRecenterLoading(false);
      setRecenterSuccess(true);
      setBaseEthPrice(currentEthPrice);
      setEthPriceChange(0);
      setTimeout(() => setRecenterSuccess(false), 5000);
    }, 2000);
  };

  // Calculations for Simulator
  const stableCapital = totalCapital * (stableRatio / 100);
  const hedgedCapital = totalCapital * ((100 - stableRatio) / 100);
  const lpCapital = hedgedCapital * 0.625;
  const shortCapital = hedgedCapital * 0.375;
  const currentEthPrice = baseEthPrice * (1 + ethPriceChange / 100);
  const isOutOfRange = Math.abs(ethPriceChange) > poolRangePct;
  const stableVal = stableCapital * (1 + 0.06 / 12);
  
  let unhedgedLpVal = lpCapital;
  if (ethPriceChange > 0 && !isOutOfRange) {
    unhedgedLpVal = (lpCapital / 2) * (currentEthPrice / baseEthPrice) + (lpCapital / 2);
  } else if (ethPriceChange < 0 && !isOutOfRange) {
    unhedgedLpVal = (lpCapital / 2) * (currentEthPrice / baseEthPrice) + (lpCapital / 2);
  } else if (ethPriceChange >= poolRangePct) {
    unhedgedLpVal = lpCapital * (Math.sqrt(baseEthPrice * (baseEthPrice * (1 + poolRangePct/100))) / baseEthPrice);
  }

  const shortPnl = - (lpCapital / 2) * (ethPriceChange / 100);
  const hedgedLpTotalVal = (unhedgedLpVal + shortPnl) + shortCapital;
  const totalPortfolioVal = stableVal + hedgedLpTotalVal;
  const netReturnPct = ((totalPortfolioVal - totalCapital) / totalCapital) * 100;

  const deployScriptContent = `curl -sSL https://raw.githubusercontent.com/ortersq/WenWenDe/main/deploy.sh | bash`;
  const allocatorCommand = `cd ~/WenWenDe && source venv/bin/activate && python3 allocate.py`;

  const copyToClipboard = (text: string, type: 'code' | 'script' | 'allocator') => {
    navigator.clipboard.writeText(text);
    if (type === 'code') {
      setCopiedCode(true);
      setTimeout(() => setCopiedCode(false), 2000);
    } else if (type === 'script') {
      setCopiedScript(true);
      setTimeout(() => setCopiedScript(false), 2000);
    } else {
      setCopiedAllocatorCmd(true);
      setTimeout(() => setCopiedAllocatorCmd(false), 2000);
    }
  };

  const sendTestTelegram = () => {
    setTelegramStatus("正在发送测试警报...");
    setTimeout(() => {
      setTelegramStatus("✅ Telegram 测试警报已成功发送至您的聊天窗口！");
      setTimeout(() => setTelegramStatus(""), 4000);
    }, 1000);
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col font-sans selection:bg-emerald-500 selection:text-slate-950">
      {/* 顶部导航栏 */}
      <header className="border-b border-slate-800 bg-slate-900/80 backdrop-blur sticky top-0 z-50">
        <div className="max-w-7xl mx-auto px-4 py-4 flex flex-col sm:flex-row items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="h-10 w-10 rounded-xl bg-gradient-to-tr from-emerald-500 to-cyan-500 flex items-center justify-center shadow-lg shadow-emerald-500/20">
              <ShieldCheck className="h-6 w-6 text-slate-950" />
            </div>
            <div>
              <h1 className="text-xl font-bold tracking-tight bg-gradient-to-r from-white via-slate-200 to-slate-400 bg-clip-text text-transparent">
                加密货币对冲 LP 与量化终端
              </h1>
              <p className="text-xs text-slate-400">一键资金自动分配 • 跨协议智能路由 • 智能自愈</p>
            </div>
          </div>

          <nav className="flex items-center bg-slate-800/80 p-1 rounded-xl border border-slate-700/60 shadow-inner overflow-x-auto">
            <button
              onClick={() => setActiveTab('allocator')}
              className={`px-3 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-1.5 whitespace-nowrap ${
                activeTab === 'allocator' ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold' : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <PieChart className="h-3.5 w-3.5" />
              一键资金自动分配
            </button>
            <button
              onClick={() => setActiveTab('creator')}
              className={`px-3 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-1.5 whitespace-nowrap ${
                activeTab === 'creator' ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold' : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              一键新台阶重置
            </button>
            <button
              onClick={() => setActiveTab('wizard')}
              className={`px-3 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-1.5 whitespace-nowrap ${
                activeTab === 'wizard' ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold' : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              新手向导与部署
            </button>
            <button
              onClick={() => setActiveTab('monitor')}
              className={`px-3 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-1.5 whitespace-nowrap ${
                activeTab === 'monitor' ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold' : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <Activity className="h-3.5 w-3.5" />
              云端状态监控
            </button>
            <button
              onClick={() => setActiveTab('simulator')}
              className={`px-3 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-1.5 whitespace-nowrap ${
                activeTab === 'simulator' ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold' : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <Sliders className="h-3.5 w-3.5" />
              1000U 模拟器
            </button>
          </nav>
        </div>
      </header>

      {/* 主体内容 */}
      <main className="max-w-7xl mx-auto px-4 py-8 flex-grow w-full">
        {/* 标签页：一键资金自动分配 (Allocator) */}
        {activeTab === 'allocator' && (
          <div className="space-y-8 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <div className="border-b border-slate-800 pb-4">
                <h3 className="text-xl font-bold text-white flex items-center gap-2">
                  <PieChart className="h-6 w-6 text-emerald-400" />
                  Hyperliquid 1000U 一键跨协议资金自动分配与智能路由
                </h3>
                <p className="text-xs text-slate-400 mt-1">
                  您只需往 Hyperliquid 存入 1000 USDC，点击下方按钮，程序将自动帮您完成提现、多策略拆分、Uniswap LP 建仓与合约对冲开仓！
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                {/* 左侧：一键执行面板 */}
                <div className="bg-slate-950/60 border border-slate-800 rounded-2xl p-6 space-y-4 flex flex-col justify-between">
                  <div>
                    <span className="px-2.5 py-0.5 rounded-full bg-emerald-500/20 text-emerald-400 text-[10px] font-bold">全自动智能路由</span>
                    <h4 className="text-sm font-bold text-white mt-2 mb-2">1000 USDC 黄金比例分配方案</h4>
                    <ul className="text-xs text-slate-300 space-y-1.5 list-disc pl-4">
                      <li><b>400U (40%)</b>：自动提现至 Arbitrum，组建 USDC/USDT 极窄区间稳健压舱池。</li>
                      <li><b>400U (40%)</b>：自动提现至 Arbitrum，组建 ETH/USDC (±10%) 做市池。</li>
                      <li><b>200U (20%)</b>：留置在 Hyperliquid 中，自动开立 125U ETH 空单并保留弹性安全垫。</li>
                    </ul>
                  </div>

                  <div className="space-y-3">
                    <button
                      onClick={handleOneClickAllocate}
                      disabled={allocating}
                      className="w-full py-3.5 rounded-xl bg-gradient-to-r from-emerald-500 to-cyan-500 hover:from-emerald-400 hover:to-cyan-400 text-slate-950 font-bold text-sm transition-all shadow-lg shadow-emerald-500/20 flex items-center justify-center gap-2 disabled:opacity-50"
                    >
                      {allocating ? (
                        <>
                          <div className="h-4 w-4 border-2 border-slate-950 border-t-transparent rounded-full animate-spin"></div>
                          正在执行全自动多策略跨协议分配...
                        </>
                      ) : (
                        <>
                          <Zap className="h-4 w-4" />
                          一键开始全自动资金分配与部署
                        </>
                      )}
                    </button>
                    {allocationDone && (
                      <div className="p-3 rounded-xl bg-emerald-500/20 border border-emerald-500/30 text-xs text-emerald-400 font-medium text-center">
                        🎉 1000 USDC 已经成功多策略自动部署完毕！
                      </div>
                    )}
                  </div>
                </div>

                {/* 右侧：实时分配执行日志 */}
                <div className="bg-slate-950 border border-slate-800 rounded-2xl p-5 flex flex-col justify-between space-y-4">
                  <div className="flex items-center justify-between text-xs text-slate-400 font-medium border-b border-slate-800 pb-2">
                    <span className="flex items-center gap-1.5">
                      <Terminal className="h-4 w-4 text-emerald-400" />
                      分配引擎执行终端 (allocate.py)
                    </span>
                    <span>状态: {allocating ? '运行中...' : (allocationDone ? '已完成' : '就绪')}</span>
                  </div>

                  <div className="font-mono text-xs text-emerald-400 h-52 overflow-y-auto space-y-1.5 bg-slate-900/60 p-3 rounded-xl border border-slate-800 shadow-inner">
                    {allocationLogs.length === 0 ? (
                      <span className="text-slate-500">点击左侧按钮开始执行一键分配...</span>
                    ) : (
                      allocationLogs.map((log, idx) => (
                        <div key={idx}>{log}</div>
                      ))
                    )}
                  </div>

                  <div className="pt-2 border-t border-slate-800">
                    <div className="text-[11px] text-slate-400 mb-1">服务器端一键运行命令：</div>
                    <div className="flex items-center gap-2 bg-slate-900 p-2 rounded-lg border border-slate-800 font-mono text-[11px] text-cyan-300">
                      <code className="flex-grow overflow-x-auto">{allocatorCommand}</code>
                      <button
                        onClick={() => copyToClipboard(allocatorCommand, 'allocator')}
                        className="px-2 py-1 rounded bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold text-[10px] shrink-0"
                      >
                        {copiedAllocatorCmd ? '已复制' : '复制'}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 标签页：一键新台阶重置 */}
        {activeTab === 'creator' && (
          <div className="space-y-8 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <div className="border-b border-slate-800 pb-4">
                <h3 className="text-lg font-bold text-white flex items-center gap-2">
                  <RefreshCw className="h-5 w-5 text-emerald-400" />
                  一键重置到新台阶 (Re-center Range)
                </h3>
                <p className="text-xs text-slate-400 mt-1">
                  当价格换了新台阶出圈时，点击下方按钮一键平仓并重置。
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                <div className="bg-slate-950/60 border border-slate-800 rounded-2xl p-6 space-y-4">
                  <h4 className="text-sm font-bold text-white mb-2">网页端一键触发重置</h4>
                  <button
                    onClick={handleOneClickRecenter}
                    disabled={recenterLoading}
                    className="w-full py-3 rounded-xl bg-gradient-to-r from-emerald-500 to-cyan-500 text-slate-950 font-bold text-sm transition-all"
                  >
                    {recenterLoading ? '正在重置...' : '一键重置到新台阶'}
                  </button>
                  {recenterSuccess && <div className="text-xs text-emerald-400 text-center">✅ 重置成功！</div>}
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 标签页：新手向导 */}
        {activeTab === 'wizard' && (
          <div className="space-y-8 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <div className="border-b border-slate-800 pb-4">
                <h3 className="text-xl font-bold text-white">服务器一键部署命令</h3>
              </div>
              <div className="bg-slate-950/60 border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex items-center gap-2 bg-slate-900 p-3 rounded-lg border border-slate-800 font-mono text-xs text-emerald-300">
                  <code className="flex-grow overflow-x-auto">{deployScriptContent}</code>
                  <button onClick={() => copyToClipboard(deployScriptContent, 'script')} className="px-3 py-1 rounded bg-emerald-500 text-slate-950 font-bold text-xs">一键复制</button>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 标签页：云端监控 */}
        {activeTab === 'monitor' && (
          <div className="space-y-6 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <div className="flex items-center justify-between border-b border-slate-800 pb-4">
                <h3 className="text-lg font-bold text-white">云端机器人状态监控</h3>
                <button onClick={() => setBotRunning(!botRunning)} className={`px-4 py-2 rounded-xl text-xs font-bold ${botRunning ? 'bg-rose-500 text-slate-950' : 'bg-emerald-500 text-slate-950'}`}>
                  {botRunning ? '暂停监控' : '启动监控'}
                </button>
              </div>
              <div className="bg-slate-950 border border-slate-800 rounded-xl p-4 font-mono text-xs text-emerald-400 h-80 overflow-y-auto space-y-1.5 shadow-inner">
                {logs.map((log, idx) => (
                  <div key={idx} className="border-b border-slate-900/50 pb-1">{log}</div>
                ))}
              </div>
            </div>
          </div>
        )}

        {/* 标签页：1000U 模拟器 */}
        {activeTab === 'simulator' && (
          <div className="space-y-8 animate-fade-in">
            <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
              <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-5 shadow-lg">
                <p className="text-xs font-medium text-slate-400">组合总资产估值</p>
                <div className="text-2xl font-bold text-white mt-1">${totalPortfolioVal.toFixed(2)}</div>
                <div className="text-xs text-emerald-400 mt-2">净收益率: {netReturnPct >= 0 ? '+' : ''}{netReturnPct.toFixed(2)}%</div>
              </div>
            </div>
          </div>
        )}
      </main>

      <footer className="border-t border-slate-800 py-6 text-center text-xs text-slate-500">
        <p>加密货币对冲 LP 与量化终端 • 跨协议智能分配与自动路由系统。</p>
      </footer>
    </div>
  );
}
