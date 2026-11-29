// 栈看门狗无窗口执行壳（incident 055 拍板实施，2026-11-29）。
// 由计划任务调起，运行 <python> scripts/stack_watchdog.py —— 决策逻辑全部在
// Python 侧（tests/test_stack_watchdog.py 真值表钉死），本壳只负责无窗口执行：
// Windows 11 默认终端为 Windows Terminal 时 powershell -WindowStyle Hidden 的
// SW_HIDE 被忽略，任务每 5 分钟会弹出可见控制台（FinanceAgentLauncher.cs 同款教训）。
// GUI 子系统进程 + CreateNoWindow 不创建任何控制台。
//
// 参数：<python 绝对路径> <stack_watchdog.py 绝对路径> <日志路径（可省略）>
// 编译：scripts/register-stack-watchdog-task.ps1 自动执行
//   csc.exe /nologo /target:winexe /out:FinanceAgentStackWatchdog.exe scripts/FinanceAgentStackWatchdog.cs
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

static class Program
{
    private static int Main(string[] args)
    {
        if (args.Length < 2)
        {
            return 2;
        }
        string pythonExe = args[0];
        string scriptPath = args[1];
        string logPath = args.Length > 2 && args[2].Length > 0
            ? args[2]
            : Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "stack-watchdog-task.log");

        if (!File.Exists(pythonExe))
        {
            Log(logPath, "PYTHON-MISSING: " + pythonExe);
            return 3;
        }
        if (!File.Exists(scriptPath))
        {
            Log(logPath, "SCRIPT-MISSING: " + scriptPath);
            return 3;
        }

        try
        {
            // args[3:] 原样透传给 python 脚本（注册脚本经此传 --repo-root <仓库根>）
            var extra = new StringBuilder();
            for (int i = 3; i < args.Length; i++)
            {
                extra.Append(' ').Append('"').Append(args[i]).Append('"');
            }
            var psi = new ProcessStartInfo
            {
                FileName = pythonExe,
                Arguments = "\"" + scriptPath + "\"" + extra.ToString(),
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                WorkingDirectory = Path.GetDirectoryName(scriptPath) ?? AppDomain.CurrentDomain.BaseDirectory,
            };

            using (Process p = Process.Start(psi))
            {
                var outTask = p.StandardOutput.ReadToEndAsync();
                var errTask = p.StandardError.ReadToEndAsync();
                p.WaitForExit();

                string stderr = errTask.Result.Trim();
                string stdout = outTask.Result.Trim();
                if (p.ExitCode != 0 || stderr.Length > 0)
                {
                    Log(logPath, string.Format(
                        "exit={0}{1}stdout: {2}{1}stderr: {3}",
                        p.ExitCode,
                        Environment.NewLine,
                        stdout.Length > 0 ? stdout : "(empty)",
                        stderr.Length > 0 ? stderr : "(empty)"));
                }
                return p.ExitCode;
            }
        }
        catch (Exception ex)
        {
            Log(logPath, "EXCEPTION: " + ex);
            return 1;
        }
    }

    private static void Log(string logPath, string message)
    {
        try
        {
            string dir = Path.GetDirectoryName(logPath);
            if (!string.IsNullOrEmpty(dir))
            {
                Directory.CreateDirectory(dir);
            }
            if (File.Exists(logPath) && new FileInfo(logPath).Length > 2 * 1024 * 1024)
            {
                File.Delete(logPath);
            }
            File.AppendAllText(
                logPath,
                DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + message + Environment.NewLine,
                Encoding.UTF8);
        }
        catch
        {
            // 日志失败不得影响看护节拍
        }
    }
}
