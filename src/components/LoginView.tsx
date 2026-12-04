import React, { useState } from 'react';
import { Lock, Eye, EyeOff, KeyRound } from 'lucide-react';
import type { AuthStateResponse } from '../types/terminal';

interface LoginViewProps {
  authState: AuthStateResponse | null;
  authLoading: boolean;
  onAuthenticated: (token: string) => void;
}

export function LoginView({ authState, authLoading, onAuthenticated }: LoginViewProps) {
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const needsSetup = Boolean(authState?.needsSetup);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);

    const trimmed = password.trim();
    if (!trimmed) {
      setErrorMsg('请输入访问密码');
      return;
    }

    if (needsSetup) {
      if (trimmed.length < 6) {
        setErrorMsg('初始化访问密码至少需要 6 位字符');
        return;
      }
      if (trimmed !== confirmPassword.trim()) {
        setErrorMsg('两次输入的密码不一致');
        return;
      }
    }

    setSubmitting(true);
    try {
      const endpoint = needsSetup ? '/api/auth/setup' : '/api/auth/login';
      const res = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: trimmed }),
      });

      const data = (await res.json().catch(() => null)) as { token?: string; error?: string } | null;
      if (!res.ok || !data?.token) {
        setErrorMsg(data?.error || '验证失败，请核对密码');
        return;
      }

      setPassword('');
      setConfirmPassword('');
      onAuthenticated(data.token);
    } catch {
      setErrorMsg('无法连接到终端验证服务');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex items-center justify-center px-4 py-12">
      <div className="w-full max-w-md rounded-xl border border-slate-800 bg-slate-900 p-6 sm:p-8 space-y-6">
        <div className="space-y-2">
          <div className="inline-flex items-center gap-2 text-xs font-medium text-emerald-400">
            {needsSetup ? <KeyRound className="h-4 w-4" /> : <Lock className="h-4 w-4" />}
            <span>{needsSetup ? '首次启用访问保护' : '私有资产与实盘控制终端'}</span>
          </div>
          <h1 className="text-xl font-bold tracking-tight text-slate-50">
            {needsSetup ? '设置监控终端访问密码' : 'WenWenDe 监控终端登录'}
          </h1>
          <p className="text-xs text-slate-400 leading-relaxed">
            {needsSetup
              ? '检测到服务器 .env 尚未配置 DASHBOARD_PASSWORD。请先设置一个访问密码（之后您也可以随时在 .env 中设置 DASHBOARD_PASSWORD 覆盖生效）。'
              : authState?.envPasswordConfigured
                ? '请输入您在服务器 .env 中维护的 DASHBOARD_PASSWORD 访问密码，验证通过后方可查看资产与操作实盘。'
                : '请输入已设置的终端访问密码，验证通过后方可查看资产与操作实盘。'}
          </p>
        </div>

        {authLoading ? (
          <div className="py-8 text-center text-sm text-slate-400">正在检查服务器访问保护状态...</div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-1.5">
              <label htmlFor="dashboard-password" className="block text-xs font-medium text-slate-300">
                {needsSetup ? '设置访问密码 (至少 6 位)' : '访问密码'}
              </label>
              <div className="relative">
                <input
                  id="dashboard-password"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete={needsSetup ? 'new-password' : 'current-password'}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={needsSetup ? '请输入至少 6 位密码' : '输入访问密码'}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 pl-3 pr-10 py-2.5 text-sm text-slate-100 placeholder:text-slate-600 focus:outline-none focus:border-emerald-500"
                />
                <button
                  type="button"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                  onClick={() => setShowPassword((prev) => !prev)}
                  className="absolute inset-y-0 right-0 px-3 flex items-center text-slate-400 hover:text-slate-200"
                >
                  {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </div>

            {needsSetup && (
              <div className="space-y-1.5">
                <label htmlFor="dashboard-password-confirm" className="block text-xs font-medium text-slate-300">
                  确认访问密码
                </label>
                <input
                  id="dashboard-password-confirm"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="再次输入密码确认"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2.5 text-sm text-slate-100 placeholder:text-slate-600 focus:outline-none focus:border-emerald-500"
                />
              </div>
            )}

            {errorMsg && (
              <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
                {errorMsg}
              </div>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="w-full py-2.5 px-4 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-sm font-semibold transition-colors disabled:opacity-50"
            >
              {submitting ? '验证中...' : needsSetup ? '保存密码并进入看板' : '验证并进入看板'}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
