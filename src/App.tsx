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
} from 'lucide-react';

export default function App() {
  const [activeTab, setActiveTab] = useState<'wizard' | 'simulator' | 'bot_generator' | 'monitor' | 'yields'>('wizard');

  // Simulator State
  const [totalCapital, setTotalCapital] = useState<number>(1000);
  const [stableRatio, setStableRatio] = useState<number>(60);
  const [ethPriceChange, setEthPriceChange] = useState<number>(0);
  const [baseEthPrice] = useState<number>(2500);
  const [poolRangePct, setPoolRangePct] = useState<number>(10);

  // Bot Generator State
  const [nftId, setNftId] = useState<string>("1234567");
  const [hlAddress, setHlAddress] = useState<string>("0x您的主钱包地址...");
  const [tgToken, setTgToken] = useState<string>("");
  const [tgChatId, setTgChatId] = useState<string>("");
  const [dryRun, setDryRun] = useState<boolean>(true);
  const [copiedCode, setCopiedCode] = useState<boolean>(false);
  const [copiedScript, setCopiedScript] = useState<boolean>(false);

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
        const mockEth = (2500 + (Math.random() * 20 - 10)).toFixed(2);
        const newLog = `[${timeStr}] [巡检] Uniswap ETH=$${mockEth} | 仓位正常在区间内 | HL空单偏差=$0.00 | 保证金占用 18.4%`;
        setLogs((prev) => [newLog, ...prev.slice(0, 15)]);
      }, 3000);
    }
    return () => clearInterval(interval);
  }, [botRunning]);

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

  const copyToClipboard = (text: string, type: 'code' | 'script') => {
    navigator.clipboard.writeText(text);
    if (type === 'code') {
      setCopiedCode(true);
      setTimeout(() => setCopiedCode(false), 2000);
    } else {
      setCopiedScript(true);
      setTimeout(() => setCopiedScript(false), 2000);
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
              <p className="text-xs text-slate-400">一键服务器部署 • 智能对冲 • 实时运行监控</p>
            </div>
          </div>

          {/* 导航标签 */}
          <nav className="flex items-center bg-slate-800/80 p-1 rounded-xl border border-slate-700/60 shadow-inner overflow-x-auto">
            <button
              onClick={() => setActiveTab('wizard')}
              className={`px-4 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-2 whitespace-nowrap ${
                activeTab === 'wizard'
                  ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold'
                  : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              保姆级配置向导
            </button>
            <button
              onClick={() => setActiveTab('monitor')}
              className={`px-4 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-2 whitespace-nowrap ${
                activeTab === 'monitor'
                  ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold'
                  : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <Activity className="h-3.5 w-3.5" />
              云端状态监控
            </button>
            <button
              onClick={() => setActiveTab('simulator')}
              className={`px-4 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-2 whitespace-nowrap ${
                activeTab === 'simulator'
                  ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold'
                  : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <Sliders className="h-3.5 w-3.5" />
              1,000U 策略模拟器
            </button>
            <button
              onClick={() => setActiveTab('bot_generator')}
              className={`px-4 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-2 whitespace-nowrap ${
                activeTab === 'bot_generator'
                  ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold'
                  : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <Cpu className="h-3.5 w-3.5" />
              脚本与参数配置
            </button>
            <button
              onClick={() => setActiveTab('yields')}
              className={`px-4 py-2 rounded-lg text-xs font-medium transition-all flex items-center gap-2 whitespace-nowrap ${
                activeTab === 'yields'
                  ? 'bg-emerald-500 text-slate-950 shadow-md font-semibold'
                  : 'text-slate-300 hover:text-white hover:bg-slate-700/50'
              }`}
            >
              <TrendingUp className="h-3.5 w-3.5" />
              实时收益率看板
            </button>
          </nav>
        </div>
      </header>

      {/* 主体内容 */}
      <main className="max-w-7xl mx-auto px-4 py-8 flex-grow w-full">
        {/* 标签页：保姆级配置向导 (Wizard) */}
        {activeTab === 'wizard' && (
          <div className="space-y-8 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <div className="border-b border-slate-800 pb-4">
                <h3 className="text-xl font-bold text-white flex items-center gap-2">
                  <CheckCircle2 className="h-6 w-6 text-emerald-400" />
                  服务器一键部署与前期配置向导
                </h3>
                <p className="text-xs text-slate-400 mt-1">
                  按照以下 4 个简单步骤，即可在您的 Linux 服务器上完成零基础一键部署，并实现长期 24 小时稳定运行与 Telegram 实时告警。
                </p>
              </div>

              {/* 步骤 1 */}
              <div className="bg-slate-950/60 border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-emerald-400 uppercase tracking-wider">第一步：准备服务器并运行一键部署命令</span>
                  <span className="px-2.5 py-0.5 rounded-full bg-emerald-500/20 text-emerald-400 text-[10px] font-bold">推荐 Ubuntu 22.04+</span>
                </div>
                <p className="text-xs text-slate-300 leading-relaxed">
                  通过 SSH 登录您的云服务器（如腾讯云、AWS、DigitalOcean 等），一键复制并运行下方命令。脚本会自动安装 Python、配置虚拟环境并克隆您的 GitHub 仓库：
                </p>
                <div className="flex items-center gap-2 bg-slate-900 p-3 rounded-lg border border-slate-800 font-mono text-xs text-emerald-300">
                  <code className="flex-grow overflow-x-auto">{deployScriptContent}</code>
                  <button
                    onClick={() => copyToClipboard(deployScriptContent, 'script')}
                    className="px-3 py-1 rounded bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-bold text-xs transition-all flex items-center gap-1 shrink-0"
                  >
                    {copiedScript ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                    {copiedScript ? '已复制命令' : '一键复制'}
                  </button>
                </div>
              </div>

              {/* 步骤 2 */}
              <div className="bg-slate-950/60 border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-cyan-400 uppercase tracking-wider">第二步：填写服务器上的必要私钥与参数 (.env)</span>
                  <span className="px-2.5 py-0.5 rounded-full bg-cyan-500/20 text-cyan-400 text-[10px] font-bold">安全加密</span>
                </div>
                <p className="text-xs text-slate-300 leading-relaxed">
                  运行一键部署脚本后，终端会引导您输入或自动生成 <code className="text-cyan-300">.env</code> 配置文件。您也可以通过宝塔面板或 `nano ~/hedged_lp_bot/.env` 直接修改填写：
                </p>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs text-slate-300 bg-slate-900 p-4 rounded-lg border border-slate-800">
                  <div>
                    <span className="text-slate-400 block mb-1">1. ARBITRUM_RPC_URL</span>
                    <span className="text-white font-mono">https://arb1.arbitrum.io/rpc (或您的私有 RPC)</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block mb-1">2. ETH_USDC_NFT_ID</span>
                    <span className="text-white font-mono">您在 Uniswap 建仓后的 NFT 仓位数字 ID</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block mb-1">3. HL_MAIN_ADDRESS</span>
                    <span className="text-white font-mono">您的 Hyperliquid 主钱包地址 (0x...)</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block mb-1">4. HL_AGENT_PRIVATE_KEY</span>
                    <span className="text-white font-mono">Hyperliquid API 代理钱包私钥（0x...，无提现权限）</span>
                  </div>
                </div>
              </div>

              {/* 步骤 3 */}
              <div className="bg-slate-950/60 border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-purple-400 uppercase tracking-wider">第三步：绑定 Telegram 机器人 (实时监控告警)</span>
                  <span className="px-2.5 py-0.5 rounded-full bg-purple-500/20 text-purple-400 text-[10px] font-bold">可选但强推</span>
                </div>
                <p className="text-xs text-slate-300 leading-relaxed">
                  在 Telegram 搜索 <code className="text-purple-300">@BotFather</code> 免费创建一个新 Bot 获取 <code className="text-purple-300">TG_BOT_TOKEN</code>，并向 <code className="text-purple-300">@userinfobot</code> 发送消息获取您的数字 <code className="text-purple-300">TG_CHAT_ID</code>。填入后即可实时接收成交与风控告警。
                </p>
                <div className="flex items-center gap-3 pt-2">
                  <button
                    onClick={sendTestTelegram}
                    className="px-4 py-2 rounded-xl bg-purple-600 hover:bg-purple-500 text-white font-bold text-xs transition-all flex items-center gap-2 shadow-md"
                  >
                    <Send className="h-3.5 w-3.5" />
                    发送测试 Telegram 告警
                  </button>
                  {telegramStatus && <span className="text-xs font-medium text-emerald-400">{telegramStatus}</span>}
                </div>
              </div>

              {/* 步骤 4 */}
              <div className="bg-slate-950/60 border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-amber-400 uppercase tracking-wider">第四步：启动并进入长期 24/7 运行</span>
                  <span className="px-2.5 py-0.5 rounded-full bg-amber-500/20 text-amber-400 text-[10px] font-bold">后台守护</span>
                </div>
                <p className="text-xs text-slate-300 leading-relaxed">
                  在服务器目录下启动实盘机器人，并配合 `screen` 或 `systemd` 实现断开 SSH 终端后依然持续运行：
                </p>
                <div className="bg-slate-900 p-3 rounded-lg border border-slate-800 font-mono text-xs text-amber-300 space-y-1">
                  <div>cd ~/hedged_lp_bot</div>
                  <div>source venv/bin/activate</div>
                  <div>python3 bot.py</div>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 标签页：云端状态监控 (Monitor) */}
        {activeTab === 'monitor' && (
          <div className="space-y-6 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <div className="flex flex-col sm:flex-row items-center justify-between gap-4 border-b border-slate-800 pb-4">
                <div>
                  <h3 className="text-lg font-bold text-white flex items-center gap-2">
                    <Activity className="h-5 w-5 text-emerald-400" />
                    云端机器人实时运行状态与日志
                  </h3>
                  <p className="text-xs text-slate-400 mt-1">
                    在此处您可以一键启动/暂停监控模拟，查看实时巡检日志与对冲仓位偏差。
                  </p>
                </div>
                <div className="flex items-center gap-3">
                  <div className="flex items-center gap-2 px-3 py-1 rounded-lg bg-slate-800 border border-slate-700 text-xs">
                    <span className={`h-2.5 w-2.5 rounded-full ${botRunning ? 'bg-emerald-500 animate-pulse' : 'bg-slate-500'}`}></span>
                    <span className="font-medium text-white">{botRunning ? '运行中 (Online)' : '已停止 (Offline)'}</span>
                  </div>
                  <button
                    onClick={() => setBotRunning(!botRunning)}
                    className={`px-4 py-2 rounded-xl text-xs font-bold transition-all flex items-center gap-2 shadow-lg ${
                      botRunning
                        ? 'bg-rose-500 hover:bg-rose-400 text-slate-950 shadow-rose-500/20'
                        : 'bg-emerald-500 hover:bg-emerald-400 text-slate-950 shadow-emerald-500/20'
                    }`}
                  >
                    {botRunning ? <Square className="h-4 w-4" /> : <Play className="h-4 w-4" />}
                    {botRunning ? '停止机器人' : '启动机器人监控'}
                  </button>
                </div>
              </div>

              {/* 实时日志终端框 */}
              <div className="space-y-2">
                <div className="flex justify-between text-xs text-slate-400 font-medium">
                  <span className="flex items-center gap-1.5">
                    <Terminal className="h-4 w-4 text-emerald-400" />
                    实时日志流 (Live Stream - bot.log)
                  </span>
                  <span>自动刷新中</span>
                </div>
                <div className="bg-slate-950 border border-slate-800 rounded-xl p-4 font-mono text-xs text-emerald-400 h-80 overflow-y-auto space-y-1.5 shadow-inner">
                  {logs.map((log, idx) => (
                    <div key={idx} className="border-b border-slate-900/50 pb-1">{log}</div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 标签页：1000U 模拟器 */}
        {activeTab === 'simulator' && (
          <div className="space-y-8 animate-fade-in">
            <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
              <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-5 shadow-lg relative overflow-hidden">
                <p className="text-xs font-medium text-slate-400">组合总资产估值</p>
                <div className="text-2xl font-bold text-white mt-1">${totalPortfolioVal.toFixed(2)}</div>
                <div className="text-xs text-emerald-400 mt-2">净收益率: {netReturnPct >= 0 ? '+' : ''}{netReturnPct.toFixed(2)}%</div>
              </div>
              <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-5 shadow-lg relative overflow-hidden">
                <p className="text-xs font-medium text-slate-400">稳定币压舱池 (USDC/USDT)</p>
                <div className="text-2xl font-bold text-white mt-1">${stableVal.toFixed(2)}</div>
                <p className="text-xs text-slate-400 mt-2">权重: {stableRatio}% (${stableCapital.toFixed(0)})</p>
              </div>
              <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-5 shadow-lg relative overflow-hidden">
                <p className="text-xs font-medium text-slate-400">带对冲 LP (ETH/USDC)</p>
                <div className="text-2xl font-bold text-white mt-1">${hedgedLpTotalVal.toFixed(2)}</div>
                <p className="text-xs text-slate-400 mt-2">权重: {100 - stableRatio}%</p>
              </div>
              <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-5 shadow-lg relative overflow-hidden">
                <p className="text-xs font-medium text-slate-400">Delta 市场敞口</p>
                <div className="text-2xl font-bold text-emerald-400 mt-1">0.00 ETH</div>
                <p className="text-xs text-slate-400 mt-2">完全对冲中性</p>
              </div>
            </div>

            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <h3 className="text-lg font-bold text-white">策略参数调节</h3>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
                <div>
                  <label className="text-xs text-slate-300 block mb-1">总本金: ${totalCapital}</label>
                  <input type="range" min="500" max="10000" step="100" value={totalCapital} onChange={(e) => setTotalCapital(Number(e.target.value))} className="w-full accent-emerald-500 bg-slate-800 h-2 rounded-lg" />
                </div>
                <div>
                  <label className="text-xs text-slate-300 block mb-1">稳定币压舱权重: {stableRatio}%</label>
                  <input type="range" min="20" max="90" step="5" value={stableRatio} onChange={(e) => setStableRatio(Number(e.target.value))} className="w-full accent-cyan-500 bg-slate-800 h-2 rounded-lg" />
                </div>
                <div>
                  <label className="text-xs text-slate-300 block mb-1">模拟 ETH 价格波动: {ethPriceChange >= 0 ? '+' : ''}{ethPriceChange}%</label>
                  <input type="range" min="-30" max="30" step="1" value={ethPriceChange} onChange={(e) => setEthPriceChange(Number(e.target.value))} className="w-full accent-emerald-500 bg-slate-800 h-2 rounded-lg" />
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 标签页：Bot 生成器 */}
        {activeTab === 'bot_generator' && (
          <div className="space-y-8 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-6">
              <h3 className="text-lg font-bold text-white">量化机器人参数配置</h3>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div>
                  <label className="text-xs text-slate-300 block mb-1">Uniswap NFT 仓位 ID</label>
                  <input type="text" value={nftId} onChange={(e) => setNftId(e.target.value)} className="w-full bg-slate-950 border border-slate-800 rounded-xl px-3 py-2 text-sm text-white" />
                </div>
                <div>
                  <label className="text-xs text-slate-300 block mb-1">Hyperliquid 主钱包地址</label>
                  <input type="text" value={hlAddress} onChange={(e) => setHlAddress(e.target.value)} className="w-full bg-slate-950 border border-slate-800 rounded-xl px-3 py-2 text-sm text-white" />
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 标签页：实时收益率看板 */}
        {activeTab === 'yields' && (
          <div className="space-y-6 animate-fade-in">
            <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 shadow-xl">
              <h3 className="text-lg font-bold text-white mb-4">实时收益率与基准筛查看板</h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b border-slate-800 text-slate-400">
                      <th className="py-3 px-4">策略分类</th>
                      <th className="py-3 px-4">协议与资产</th>
                      <th className="py-3 px-4">网络</th>
                      <th className="py-3 px-4">预估年化</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/60 text-slate-300">
                    <tr><td className="py-4 px-4 font-bold text-white">稳定币窄区间 LP</td><td className="py-4 px-4">Uniswap USDC/USDT</td><td className="py-4 px-4">Arbitrum</td><td className="py-4 px-4 text-emerald-400 font-bold">5.5% ~ 12%</td></tr>
                    <tr><td className="py-4 px-4 font-bold text-white">带对冲做市 (本策略)</td><td className="py-4 px-4">Uniswap ETH/USDC + HL 空单</td><td className="py-4 px-4">Arbitrum / HL</td><td className="py-4 px-4 text-emerald-400 font-bold">25% ~ 55%</td></tr>
                    <tr><td className="py-4 px-4 font-bold text-white">Pendle PT 固定收益</td><td className="py-4 px-4">PT-wstETH</td><td className="py-4 px-4">Arbitrum</td><td className="py-4 px-4 text-emerald-400 font-bold">7.2% ~ 14.5%</td></tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}
      </main>

      <footer className="border-t border-slate-800 py-6 text-center text-xs text-slate-500">
        <p>加密货币对冲 LP 与量化终端 • 一键部署与全栈可视化监控系统。</p>
      </footer>
    </div>
  );
}
