import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { analyzeBackendLogs, formatDiagnosticsCliReport } from './src/utils/logDiagnostics';
import type { BotStatePayload } from './src/types/terminal';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

function readLinesSafe(filePath: string): string[] {
  if (!fs.existsSync(filePath)) return [];
  try {
    return fs
      .readFileSync(filePath, 'utf-8')
      .split(/\r?\n/)
      .filter((line) => line.trim().length > 0);
  } catch {
    return [];
  }
}

function readJsonSafe<T>(filePath: string): T | null {
  if (!fs.existsSync(filePath)) return null;
  try {
    return JSON.parse(fs.readFileSync(filePath, 'utf-8')) as T;
  } catch {
    return null;
  }
}

function main() {
  const args = process.argv.slice(2);
  let days = 7;
  let asJson = false;
  let logFilePath = path.resolve(__dirname, 'bot.log');

  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i];
    if (arg === '--json') {
      asJson = true;
    } else if (arg === '--days' && args[i + 1]) {
      const parsed = Number.parseInt(args[i + 1], 10);
      if (Number.isFinite(parsed) && parsed > 0) days = Math.min(30, parsed);
      i += 1;
    } else if (arg === '--file' && args[i + 1]) {
      logFilePath = path.resolve(process.cwd(), args[i + 1]);
      i += 1;
    }
  }

  const rawLogLines = readLinesSafe(logFilePath);
  const historyJsonlLines = readLinesSafe(path.resolve(__dirname, 'bot_history.jsonl'));
  const eventJsonlLines = readLinesSafe(path.resolve(__dirname, 'bot_events.jsonl'));
  const botState = readJsonSafe<BotStatePayload>(path.resolve(__dirname, 'bot_state.json'));

  const report = analyzeBackendLogs({
    rawLogLines,
    historyJsonlLines,
    eventJsonlLines,
    botState,
    days,
  });

  if (asJson) {
    console.log(JSON.stringify(report, null, 2));
  } else {
    console.log(formatDiagnosticsCliReport(report));
  }
}

main();
