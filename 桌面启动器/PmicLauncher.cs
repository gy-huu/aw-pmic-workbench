using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: System.Reflection.AssemblyTitle("AW PMIC辅助工作台")]
[assembly: System.Reflection.AssemblyCompany("AW Design Workbench")]
[assembly: System.Reflection.AssemblyProduct("AW PMIC辅助工作台")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]

internal sealed class ServerHealth
{
    internal bool Busy;
    internal string AppHash;
}

internal static class PmicLauncher
{
    internal const string Title = "AW PMIC辅助工作台 V1.0 正式版";
    internal const int DefaultPort = 18746;
    internal const int BusyExitCode = 4;
    internal static int Port = DefaultPort;
    internal static string Origin { get { return "http://127.0.0.1:" + Port; } }
    internal static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    internal static readonly string Office = Path.Combine(Root, "员工工作台");
    internal static readonly string Script = Path.Combine(Root, "launch.py");
    internal static readonly string Server = Path.Combine(Office, "server.py");
    private static readonly string BundledPython = Path.Combine(Root, @"runtime\pythonw.exe");
    internal static string Python = BundledPython;
    internal static string PythonOptions { get { return Python == BundledPython ? "-I -B -X utf8 " : "-B -X utf8 "; } }
    internal const string RepairRuntime = "内置运行环境（runtime\\pythonw.exe、_sqlite3.pyd、Python 3.12 组件或 SHA256SUMS.txt）缺失或损坏，请修复安装或重新解压完整的便携包。";

    [DllImport("user32.dll")] private static extern bool SetProcessDPIAware();
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern bool GetBinaryType(string path, out uint type);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern IntPtr CreateFileW(string path, uint access, uint share, IntPtr security,
        uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern uint GetFinalPathNameByHandleW(IntPtr file, StringBuilder path, uint capacity, uint flags);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern int LCMapStringEx(string locale, uint flags, string src, int length,
        StringBuilder dst, int capacity, IntPtr version, IntPtr reserved, IntPtr sort);

    private static bool ValidRuntime(string manifest, string[] appEntries)
    {
        uint type;
        if (!File.Exists(manifest) || !GetBinaryType(Python, out type) || type != 6) return false; // SCS_64BIT_BINARY
        var required = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            "runtime/pythonw.exe", "runtime/python.exe", "runtime/python312.dll", "runtime/python312._pth", "runtime/python312.zip"
        };
        // Normal startup checks the runtime. Offline diagnosis also checks every
        // declared file and requires the app entry points to appear in the manifest.
        bool diagnose = appEntries != null;
        if (diagnose)
        {
            required.Add("PMIC_ONLY");
            required.Add("launch.py");
            foreach (string entry in appEntries) required.Add("员工工作台/" + entry);
        }
        const string bundledSqlite = "runtime/DLLs/_sqlite3.pyd", flatSqlite = "runtime/_sqlite3.pyd";
        var verified = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        using (var sha = SHA256.Create())
        {
            foreach (string line in File.ReadLines(manifest, new UTF8Encoding(false, true)))
            {
                if (line.Length <= 66 || line[64] != ' ' || line[65] != ' ') return false;
                string name = line.Substring(66);
                // Honor the layout declared by this package, including flat
                // embedded distributions and builds using Python's DLLs folder.
                if (String.Equals(name, bundledSqlite, StringComparison.OrdinalIgnoreCase) ||
                    String.Equals(name, flatSqlite, StringComparison.OrdinalIgnoreCase)) required.Add(name);
                if (!diagnose && !required.Contains(name)) continue;
                if (diagnose)
                {
                    foreach (string part in name.Split('/'))
                        if (part.Length == 0 || part.EndsWith(".") || part.EndsWith(" ") ||
                            part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
                            Regex.IsMatch(part, @"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)", RegexOptions.IgnoreCase))
                            throw new InvalidDataException("SHA256SUMS.txt 路径无效，请修复安装。");
                }
                string path = Path.Combine(Root, name);
                if (!verified.Add(name) || !File.Exists(path))
                    throw new InvalidDataException("清单路径重复或文件缺失，请修复安装 " + name.Replace('/', '\\'));
                using (var stream = File.OpenRead(path))
                {
                    string digest = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "");
                    if (!line.StartsWith(digest, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("文件摘要不匹配，请修复安装 " + name.Replace('/', '\\'));
                }
            }
        }
        foreach (string name in required)
            if (!verified.Contains(name))
                throw new InvalidDataException("SHA256SUMS.txt 清单缺项，请修复安装 " + name.Replace('/', '\\'));
        return verified.Contains(bundledSqlite) || verified.Contains(flatSqlite);
    }

    private static void CheckFiles(bool diagnose = false)
    {
        // Keep in sync with launch.py CORE_ENTRIES (also used without a manifest).
        var entries = new[] {
            "server.py", "desk_access.py", "jobs.py", "runner.py", "model_router.py",
            "team.py", "snapshots.py", "packets.py", "knowledge.py", "calc_verify.py",
            "core_store.py", "core_context.py", "core_capture.py", "core_intake.py", "core_export.py",
            "core_service.py", "core_jobs.py", "core_agent.py", "core_skills.py", "core_sysread.py", "design_gate.py",
            "core_review.py", "core_retention.py", "core_wave.py", "core_delta.py", "core_basis.py",
            "core_peer.py", "core_collab.py", "core_demand.py",
            "core.html", "core.css", "core.js", "core_collab.js", "access.js", "entry.html",
            "teamdesk.css", "design_view.js", "design_view.css", "core_review.js", "core_review.css",
            "core_knowledge.js", "core_knowledge.css"
        };
        string manifest = Path.Combine(Root, "SHA256SUMS.txt");
        if (Directory.Exists(Path.Combine(Root, "runtime")) || File.Exists(manifest))
        {
            if (!ValidRuntime(manifest, diagnose ? entries : null)) throw new InvalidDataException(RepairRuntime);
        }
        else
            Python = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                  @"Programs\Python\Python312\pythonw.exe");
        string marker = Path.Combine(Root, "PMIC_ONLY");
        const string signature = "aw.pmic.v1"; // server.py requires exact marker bytes.
        if (!File.Exists(marker) || new FileInfo(marker).Length != signature.Length ||
            Encoding.UTF8.GetString(File.ReadAllBytes(marker)) != signature)
            throw new InvalidDataException("PMIC_ONLY 标记缺失或无效，请修复安装。");
        foreach (string path in new[] { Python, Script })
            if (!File.Exists(path)) throw new FileNotFoundException("安装不完整，缺少 " + Path.GetFileName(path));
        foreach (string name in entries)
            if (!File.Exists(Path.Combine(Office, name)))
                throw new FileNotFoundException("安装不完整，缺少 员工工作台\\" + name);
    }

    private static bool Acquire(Mutex mutex, int timeout)
    {
        try { return mutex.WaitOne(timeout); }
        catch (AbandonedMutexException) { return true; }
    }

    private static bool Held(Mutex mutex)
    {
        if (!Acquire(mutex, 0)) return true;
        mutex.ReleaseMutex();
        return false;
    }

    private static int SignalQuit(Mutex tray, EventWaitHandle signal, EventWaitHandle declined)
    {
        declined.Reset();
        signal.Set();
        var clock = Stopwatch.StartNew();
        while (clock.ElapsedMilliseconds < 8000)
        {
            if (Acquire(tray, 100))
            {
                tray.ReleaseMutex();
                return 0;
            }
            if (declined.WaitOne(0))
            {
                WriteError("托盘复核时工作台忙或状态不可用，已取消退出。");
                return BusyExitCode;
            }
        }
        return 1;
    }

    internal static string NormalizeFinalPath(string path)
    {
        if (path.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase))
            return @"\\" + path.Substring(8);
        if (path.StartsWith(@"\\?\", StringComparison.Ordinal) && path.Length >= 7 && path[5] == ':')
            return path.Substring(4);
        return path;
    }

    private static string ResolveDirectory(string path)
    {
        // Match server.py's Path(__file__).resolve() across junctions, SUBST and short names.
        const uint FILE_SHARE_READ = 1, FILE_SHARE_WRITE = 2, FILE_SHARE_DELETE = 4;
        const uint OPEN_EXISTING = 3, FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;
        IntPtr handle = CreateFileW(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            IntPtr.Zero, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, IntPtr.Zero);
        if (handle == new IntPtr(-1)) return path;
        try
        {
            var buffer = new StringBuilder(512);
            uint size = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Capacity, 0);
            if (size >= buffer.Capacity)
            {
                // On insufficient space the returned length includes the terminating NUL.
                buffer = new StringBuilder(checked((int)size));
                size = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Capacity, 0);
            }
            return size > 0 && size < buffer.Capacity ? NormalizeFinalPath(buffer.ToString()) : path;
        }
        finally { CloseHandle(handle); }
    }

    internal static string ComputeAppHash(string appRoot)
    {
        // Match ntpath.normcase(ntpath.abspath(...)), including drive and UNC roots.
        string path = Path.GetFullPath(appRoot == "" ? "." : appRoot.Replace('/', '\\'));
        string trimmed = path.TrimEnd('\\');
        if (trimmed != Path.GetPathRoot(path).TrimEnd('\\')) path = trimmed;
        path = ResolveDirectory(path);
        // CPython 3.12 calls LCMapStringEx with LOCALE_NAME_INVARIANT.
        const uint LCMAP_LOWERCASE = 0x100;
        var lower = new StringBuilder(path.Length + 1);
        if (LCMapStringEx("", LCMAP_LOWERCASE, path, -1, lower, lower.Capacity,
                          IntPtr.Zero, IntPtr.Zero, IntPtr.Zero) == 0) throw new Win32Exception();
        using (var sha = SHA256.Create())
        {
            byte[] digest = sha.ComputeHash(Encoding.UTF8.GetBytes(lower.ToString()));
            return BitConverter.ToString(digest, 0, 8).Replace("-", "").ToLowerInvariant();
        }
    }

    internal static ServerHealth ParseHealth(string json)
    {
        var parser = new JavaScriptSerializer { MaxJsonLength = 32768, RecursionLimit = 8 };
        var h = parser.Deserialize<Dictionary<string, object>>(json);
        object value, busy, hash;
        if (h == null || !h.TryGetValue("service", out value) || !Equals(value, "staff-desk-v1") ||
            !h.TryGetValue("core", out value) || !Equals(value, "aw.core.v1") ||
            !h.TryGetValue("coreOnly", out value) || !Equals(value, true) ||
            !h.TryGetValue("release", out value) || !Equals(value, "1.0-pmic") ||
            !h.TryGetValue("edition", out value) || !Equals(value, "pmic"))
            throw new InvalidDataException("无法识别工作台服务状态。");
        // Earlier PMIC servers do not include either optional field.
        if (h.TryGetValue("busy", out busy) && !(busy is bool))
            throw new InvalidDataException("无法识别工作台作业状态。");
        if (h.TryGetValue("appHash", out hash) && (!(hash is string) ||
            ((string)hash != "" && !Regex.IsMatch((string)hash, @"\A[0-9A-Fa-f]{16}\z"))))
            throw new InvalidDataException("无法识别工作台目录标识。");
        return new ServerHealth { Busy = Equals(busy, true), AppHash = (string)hash ?? "" };
    }

    private static InvalidOperationException OtherDirectory()
    {
        return new InvalidOperationException("本机端口 " + Port +
            " 已被另一目录的 PMIC辅助工作台占用。请先从系统托盘彻底退出该副本，再启动当前版本。");
    }

    internal static void CheckDirectory(ServerHealth health)
    {
        if (health != null && !String.IsNullOrEmpty(health.AppHash) &&
            !String.Equals(health.AppHash, ComputeAppHash(Root), StringComparison.OrdinalIgnoreCase))
            throw OtherDirectory();
    }

    internal static int QuitStatus(ServerHealth health, bool force)
    {
        CheckDirectory(health);
        return health != null && health.Busy && !force ? BusyExitCode : 0;
    }

    internal static bool ConfirmStop(ServerHealth health)
    {
        if (QuitStatus(health, false) == 0) return true;
        return MessageBox.Show("检测到当前仍有 AI 作业正在运行或等待落库，此时停止服务将中断当前任务。\n\n是否仍要强制继续？",
            Title, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string mode = "";
        bool force = false, explicitPort = false;
        for (int i = 0; i < args.Length; ++i)
        {
            string arg = args[i];
            if (arg == "--port" || arg.StartsWith("--port=", StringComparison.Ordinal))
            {
                explicitPort = true;
                string value = arg == "--port" ? (++i < args.Length ? args[i] : "") : arg.Substring(7);
                if (!int.TryParse(value, out Port) || Port < 1 || Port > 65535 ||
                    Port == 8743 || Port == 18743 || Port == 18745) return 2;
            }
            else if (!force && arg == "--force") force = true;
            else if (!force && mode == "" && arg == "--force-quit") { mode = "--quit"; force = true; }
            else if (mode == "" && (arg == "--silent" || arg == "--browser" ||
                                     arg == "--quit" || arg == "--diagnose")) mode = arg;
            else return 2;
        }
        if (force && mode != "--quit") return 2;
        try
        {
            if (mode == "--diagnose")
            {
                CheckFiles(diagnose: true);
                Console.WriteLine("AW PMIC Desktop ready V1.0");
                return 0;
            }
            // Create the events first so even requests arriving during startup are delivered.
            string suffix = Port == DefaultPort ? "" : "-" + Port;
            string appHash = ComputeAppHash(Root);
            using (var quit = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-Quit-v1" + suffix))
            using (var forceQuit = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-ForceQuit-v1" + suffix))
            using (var declined = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-QuitDeclined-v1" + suffix))
            using (var open = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-OpenUI-v1" + suffix))
            using (var browser = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-Browser-v1" + suffix))
            using (var dirQuit = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-DirQuit-v1-" + appHash))
            using (var dirForceQuit = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-DirForceQuit-v1-" + appHash))
            using (var dirDeclined = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\AW-PMIC-Workbench-DirDeclined-v1-" + appHash))
            using (var portOwnerMutex = new Mutex(false, @"Local\AW-PMIC-Workbench-Owner-v1" + suffix + "-" + appHash))
            using (var dirTrayMutex = new Mutex(false, @"Local\AW-PMIC-Workbench-DirTray-v1-" + appHash))
            using (var mutex = new Mutex(false, @"Local\AW-PMIC-Workbench-Tray-v1" + suffix))
            {
                bool acquired = Acquire(mutex, 0);
                bool ownsPort = false, ownsDirectory = false;
                try
                {
                    if (mode == "--quit")
                    {
                        // The installer knows the directory but not a custom port.
                        // Route directly to that tray, without probing a different copy.
                        if (!explicitPort && (acquired || !Held(portOwnerMutex)) && Held(dirTrayMutex))
                            return SignalQuit(dirTrayMutex, force ? dirForceQuit : dirQuit, dirDeclined);
                        if (acquired) return 0;
                        var health = Tray.ReadHealth(quick: true, allowUnavailable: true);
                        // A stopped server or legacy response provides no directory proof.
                        // Force overrides busy, never ownership. QuitStatus checks any hash.
                        if ((health == null || String.IsNullOrEmpty(health.AppHash)) && !Held(portOwnerMutex))
                            throw OtherDirectory();
                        if (QuitStatus(health, force) == BusyExitCode)
                        {
                            WriteError("检测到当前仍有 AI 作业正在运行或等待落库，已取消退出。强制退出请使用 --quit --force。");
                            return BusyExitCode;
                        }
                        return SignalQuit(mutex, force ? forceQuit : quit, declined);
                    }
                    if (!acquired)
                    {
                        // The named events are shared by installed and portable copies.
                        var health = Tray.ReadStartingHealth();
                        CheckDirectory(health);
                        if ((health == null || String.IsNullOrEmpty(health.AppHash)) && !Held(portOwnerMutex))
                            throw OtherDirectory();
                        if (mode == "") open.Set();
                        if (mode == "--browser") browser.Set();
                        return 0;
                    }
                    quit.Reset();
                    forceQuit.Reset();
                    ownsPort = Acquire(portOwnerMutex, 0);
                    if (!ownsPort) throw OtherDirectory();
                    ownsDirectory = Acquire(dirTrayMutex, 0);
                    if (!ownsDirectory)
                        throw new InvalidOperationException("本目录的 PMIC辅助工作台已在其他端口运行。请先从系统托盘退出。");
                    CheckFiles();
                    foreach (string key in new[] { "PYTHONPATH", "PYTHONHOME", "PYTHONINSPECT", "PYTHONSTARTUP" })
                        Environment.SetEnvironmentVariable(key, null);
                    Environment.SetEnvironmentVariable("PYTHONNOUSERSITE", "1");
                    SetProcessDPIAware();
                    Application.EnableVisualStyles();
                    using (var tray = new Tray(mode, open, browser, quit, forceQuit, declined,
                                               dirQuit, dirForceQuit, dirDeclined))
                    {
                        Application.Run(tray);
                        return tray.ExitCode;
                    }
                }
                finally
                {
                    if (ownsDirectory) dirTrayMutex.ReleaseMutex();
                    if (ownsPort) portOwnerMutex.ReleaseMutex();
                    if (acquired) mutex.ReleaseMutex();
                }
            }
        }
        catch (Exception ex)
        {
            if (mode == "" || mode == "--browser") Error(ex.Message);
            else WriteError(ex.Message);
            return 1;
        }
    }

    internal static void WriteError(string message)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(message + Environment.NewLine);
        Console.OpenStandardError().Write(bytes, 0, bytes.Length);
    }

    internal static void Error(string message)
    {
        MessageBox.Show(message, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
    }

    private static IEnumerable<string> Browsers()
    {
        foreach (string exe in new[] { "msedge.exe", "chrome.exe" })
        {
            foreach (var hive in new[] { Registry.LocalMachine, Registry.CurrentUser })
            {
                using (var key = hive.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\App Paths\" + exe))
                    if (key != null) yield return (key.GetValue(null) as string ?? "").Trim('"');
            }
            string path = exe == "msedge.exe" ? @"Microsoft\Edge\Application" : @"Google\Chrome\Application";
            foreach (var id in new[] { Environment.SpecialFolder.ProgramFilesX86, Environment.SpecialFolder.ProgramFiles })
                yield return Path.Combine(Environment.GetFolderPath(id), path, exe);
        }
    }

    internal static void OpenWindow(string url, bool browser)
    {
        if (!browser)
            foreach (string exe in Browsers())
            {
                if (exe.IndexOfAny(Path.GetInvalidPathChars()) >= 0 || !Path.IsPathRooted(exe) || !File.Exists(exe)) continue;
                try
                {
                    StartDetached(new ProcessStartInfo(exe, "--app=\"" + url + "\"") { UseShellExecute = false });
                    return;
                }
                catch (Win32Exception) { }
            }
        StartDetached(new ProcessStartInfo(url) { UseShellExecute = true });
    }

    internal static void StartDetached(ProcessStartInfo info)
    {
        using (Process.Start(info)) { }
    }
}

internal sealed class Tray : ApplicationContext
{
    private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RunName = "AW-PMIC-Workbench";
    private const string StoppedText = PmicLauncher.Title + " · 服务已停止（双击重新启动）";
    private static readonly string RunValue = "\"" + Application.ExecutablePath + "\" --silent";
    private readonly NotifyIcon icon = new NotifyIcon();
    private readonly ContextMenuStrip menu = new ContextMenuStrip();
    private readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 100 };
    private readonly EventWaitHandle open, browser;
    private readonly object gate = new object();
    private volatile bool stopping;
    private bool busy;
    private bool confirming;
    private bool restartRequested;
    private OwnedServer owned;
    private Process helper;
    internal int ExitCode;

    internal Tray(string mode, EventWaitHandle open, EventWaitHandle browser, EventWaitHandle quit,
                  EventWaitHandle forceQuit, EventWaitHandle declined, EventWaitHandle dirQuit,
                  EventWaitHandle dirForceQuit, EventWaitHandle dirDeclined)
    {
        this.open = open;
        this.browser = browser;
        ToolStripItem primary = menu.Items.Add("打开 PMIC辅助工作台（独立窗口）", null, delegate { open.Set(); });
        primary.Font = new Font(menu.Font, FontStyle.Bold);
        menu.Items.Add("在默认浏览器标签页中打开", null, delegate { browser.Set(); });
        Add("打开工程师使用指南", delegate {
            PmicLauncher.OpenWindow(new Uri(Path.Combine(PmicLauncher.Root, "工程师使用指南.html")).AbsoluteUri, false);
        });
        Add("AI 技能安装与状态管理...", delegate {
            PmicLauncher.StartDetached(new ProcessStartInfo(Path.Combine(PmicLauncher.Root, "安装AI技能.exe")) {
                WorkingDirectory = PmicLauncher.Root, UseShellExecute = false, CreateNoWindow = true
            });
        });
        Add("打开 EDA 导出工具目录", delegate {
            PmicLauncher.StartDetached(new ProcessStartInfo(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe"),
                "\"" + Path.Combine(PmicLauncher.Root, "EDA导出工具") + "\"") { UseShellExecute = false });
        });
        menu.Items.Add(new ToolStripSeparator());
        var auto = new ToolStripMenuItem("开机自动后台静默运行");
        menu.Items.Add(auto);
        menu.Opening += delegate {
            try
            {
                using (var key = Registry.CurrentUser.OpenSubKey(RunKey))
                    auto.Checked = key != null && String.Equals(key.GetValue(RunName) as string, RunValue,
                                                               StringComparison.OrdinalIgnoreCase);
                auto.Enabled = true;
            }
            catch (UnauthorizedAccessException) { auto.Enabled = false; }
        };
        auto.Click += delegate {
            try
            {
                using (var key = Registry.CurrentUser.CreateSubKey(RunKey))
                {
                    if (auto.Checked) key.DeleteValue(RunName, false);
                    else key.SetValue(RunName, RunValue);
                }
            }
            catch (Exception ex) { PmicLauncher.Error("无法更改开机设置。\n" + ex.Message); }
        };
        menu.Items.Add("重启后台服务", null, delegate { restartRequested = true; });
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("彻底退出后台服务", null, delegate {
            bool force;
            if (CanStopOwned(out force)) (force ? forceQuit : quit).Set();
        });

        icon.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        icon.Text = PmicLauncher.Title + " · 正在启动";
        icon.ContextMenuStrip = menu;
        int lastClickTick = unchecked(Environment.TickCount - SystemInformation.DoubleClickTime);
        icon.MouseClick += delegate(object sender, MouseEventArgs e) {
            int now = Environment.TickCount;
            if (e.Button == MouseButtons.Left && unchecked((uint)(now - lastClickTick)) >= SystemInformation.DoubleClickTime)
            {
                lastClickTick = now;
                open.Set();
            }
        };
        icon.Visible = true;
        // Keep the message pump responsive to --quit during HTTP and Python startup.
        bool initial = true;
        timer.Tick += delegate {
            if (forceQuit.WaitOne(0) || dirForceQuit.WaitOne(0)) { Stop(); return; }
            bool byDirectory = dirQuit.WaitOne(0);
            if (byDirectory || quit.WaitOne(0))
            {
                if (TryStopIdle()) Stop();
                else (byDirectory ? dirDeclined : declined).Set();
                return;
            }
            // A request (including restart) owns the child until its UI continuation runs.
            if (busy || stopping || confirming) return;
            if (initial) { initial = false; Request(mode, true); }
            else if (restartRequested)
            {
                restartRequested = false;
                bool force;
                if (CanStopOwned(out force) && (force || TryStopIdle())) Request("restart", false);
            }
            else if (!HandleOwnedExit())
            {
                string pending = TakeOpenRequest();
                if (pending != null) Request(pending, false);
            }
        };
        timer.Start();
    }

    // A job can start between the CLI health check and this timer tick.
    // A missing or unreadable health response is never permission to kill a live child.
    private bool TryStopIdle()
    {
        lock (gate)
        {
            if (owned == null || owned.Exited) return true;
            try
            {
                var health = ReadHealth(quick: true);
                return health != null && PmicLauncher.QuitStatus(health, false) == 0 && owned.StopIfIdle();
            }
            catch (Exception) { return false; }
        }
    }

    private bool CanStopOwned(out bool force)
    {
        force = false;
        lock (gate)
        {
            if (stopping || confirming) return false;
            if (owned == null || owned.Exited) return true;
        }
        confirming = true; // A modal dialog pumps the timer and tray events.
        try
        {
            ServerHealth health;
            try { health = ReadHealth(allowUnavailable: true, quick: true); }
            catch (TimeoutException) { health = null; }
            if (health == null)
            {
                var reply = MessageBox.Show("当前无法读取后台服务状态（可能正在启动或响应超时），此时停止将中断在途任务。\n\n是否仍要强制继续？",
                    PmicLauncher.Title, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2);
                if (reply != DialogResult.Yes || stopping) return false;
                force = true;
                return true;
            }
            if (!PmicLauncher.ConfirmStop(health) || stopping) return false;
            force = health.Busy; // Only an explicit Yes authorizes a forced stop.
            return true;
        }
        catch (Exception ex) { PmicLauncher.Error(ex.Message); return false; }
        finally { confirming = false; }
    }

    // Auto-reset events retain signals while busy. Consume one only when we can act on it.
    private string TakeOpenRequest()
    {
        if (open.WaitOne(0)) return "";
        return browser.WaitOne(0) ? "--browser" : null;
    }

    private void Add(string label, Action action)
    {
        menu.Items.Add(label, null, delegate {
            try { action(); }
            catch (Exception ex) { PmicLauncher.Error(ex.Message); }
        });
    }

    // Called under gate, including during intentional restart and tray shutdown.
    private void StopOwned()
    {
        if (owned == null) return;
        owned.Dispose();
        owned = null;
    }

    private int? CollectOwnedExit()
    {
        lock (gate)
        {
            if (owned == null || !owned.Exited) return null;
            int code = owned.SafeExitCode();
            StopOwned();
            return code;
        }
    }

    private bool HandleOwnedExit()
    {
        int? exitCode = CollectOwnedExit();
        if (!exitCode.HasValue) return false;
        icon.Text = StoppedText;
        if (exitCode != 0)
            icon.ShowBalloonTip(5000, PmicLauncher.Title,
                "后台服务意外停止。请双击托盘图标重新启动。", ToolTipIcon.Warning);
        return true;
    }

    // Only access the Process under gate. Either shutdown or Capture may finish it first.
    private void StopHelper()
    {
        if (helper == null) return;
        try
        {
            if (!helper.HasExited)
            {
                helper.Kill();
                helper.WaitForExit(3000);
            }
        }
        catch (InvalidOperationException) { }
        catch (Win32Exception) { } // It may have exited between HasExited and Kill.
        finally { helper.Dispose(); helper = null; }
    }

    private void Drain()
    {
        stopping = true;
        lock (gate)
        {
            StopOwned();
            StopHelper();
        }
    }

    private void Stop()
    {
        timer.Stop();
        icon.Visible = false;
        Drain();
        ExitThread();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            timer.Dispose();
            if (!stopping) Drain();
            icon.Dispose();
            menu.Dispose();
        }
        base.Dispose(disposing);
    }

    private async void Request(string mode, bool initial)
    {
        busy = true;
        bool ready = false;
        bool spawnedNew = false;
        try
        {
            spawnedNew = await Task.Run(() => EnsureServer(mode == "restart"));
            // Record ownership before waiting, so a startup timeout cannot lose it.
            if (spawnedNew) await Task.Run(() => WaitForServer());
            if (stopping || HandleOwnedExit()) return;
            ready = true;
            icon.Text = PmicLauncher.Title + " · 后台运行中";
            if (mode == "--silent") mode = TakeOpenRequest();
            if (mode == "" || mode == "--browser")
            {
                string entry = await Task.Run(() => EntryUrl());
                if (!stopping && !HandleOwnedExit()) PmicLauncher.OpenWindow(entry, mode == "--browser");
            }
        }
        catch (Exception ex)
        {
            if (stopping || (ready && HandleOwnedExit())) return;
            if (!ready && (spawnedNew || mode == "restart"))
            {
                lock (gate) StopOwned();
                icon.Text = StoppedText;
            }
            else if (!ready)
            {
                if (HandleOwnedExit()) return;
                if (owned != null)
                {
                    PmicLauncher.Error("工作台后台服务正忙，请稍后再试。现有后台任务仍在继续运行。");
                    return;
                }
            }
            // Never echo a launch exception containing the short-lived URL.
            if (mode == "--silent") PmicLauncher.WriteError(ex.Message);
            else PmicLauncher.Error(ready ? "无法打开工作台。请核对浏览器、Windows 账号和工作台版本。" : ex.Message);
            if (initial && !ready && !stopping) { ExitCode = 1; Stop(); }
        }
        finally { busy = false; }
    }

    private static InvalidOperationException Occupied()
    {
        return new InvalidOperationException("本机端口 " + PmicLauncher.Port +
            " 已被占用，或服务版本与 PMIC V1.0 不符。请核对后再试。现有进程已保留。");
    }

    private static bool Healthy(bool starting)
    {
        var health = ReadHealth(starting);
        PmicLauncher.CheckDirectory(health);
        return health != null;
    }

    internal static ServerHealth ReadStartingHealth()
    {
        // The mutex precedes the Python listener. Retry only transient failures,
        // never a response with an unexpected service or directory identity.
        var clock = Stopwatch.StartNew();
        while (clock.ElapsedMilliseconds < 5000)
        {
            var health = ReadHealth(allowUnavailable: true, quick: true);
            if (health != null) return health;
            Thread.Sleep(250);
        }
        // The caller must verify the directory-specific owner before queuing an open request.
        return null;
    }

    internal static ServerHealth ReadHealth(bool allowUnavailable = false, bool quick = false)
    {
        var req = (HttpWebRequest)WebRequest.Create(PmicLauncher.Origin + "/health");
        req.Proxy = null;
        req.AllowAutoRedirect = false;
        req.KeepAlive = false;
        req.Timeout = req.ReadWriteTimeout = quick ? 600 : 1000;
        req.MaximumResponseHeadersLength = 16;
        try
        {
            using (var deadline = new System.Threading.Timer(delegate { req.Abort(); }, null, req.Timeout + 100, Timeout.Infinite))
            using (var response = (HttpWebResponse)req.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
            {
                if (response.StatusCode != HttpStatusCode.OK || response.ContentLength > 32768) throw Occupied();
                var body = new char[32769];
                int size = reader.ReadBlock(body, 0, body.Length);
                if (size == body.Length) throw Occupied();
                return PmicLauncher.ParseHealth(new string(body, 0, size));
            }
        }
        catch (WebException ex)
        {
            using (var response = ex.Response as HttpWebResponse)
                if (allowUnavailable && response != null && response.StatusCode == HttpStatusCode.ServiceUnavailable)
                    return null;
            if (ex.Status == WebExceptionStatus.ConnectFailure) return null;
            // Windows can take over a second to report a refused loopback connection.
            if (ex.Status == WebExceptionStatus.Timeout || ex.Status == WebExceptionStatus.RequestCanceled)
            {
                // server.py binds before recovering the local database and serving HTTP.
                if (allowUnavailable) return null;
                if (quick) throw new TimeoutException("工作台状态查询超时，已取消操作。请稍后重试。");
                try
                {
                    using (var tcp = new TcpClient())
                    {
                        var ar = tcp.BeginConnect(IPAddress.Loopback, PmicLauncher.Port, null, null);
                        using (var done = ar.AsyncWaitHandle)
                            if (done.WaitOne(2500)) tcp.EndConnect(ar);
                    }
                }
                catch (SocketException err) { if (err.SocketErrorCode == SocketError.ConnectionRefused) return null; }
            }
        }
        catch (ArgumentException) { }
        catch (InvalidDataException) { }
        catch (InvalidOperationException) { }
        catch (IOException) { }
        throw Occupied();
    }

    private bool EnsureServer(bool restart)
    {
        bool local;
        lock (gate)
        {
            if (stopping) return false;
            if (restart) StopOwned();
            local = owned != null;
            if (local && owned.Exited) return false; // Let the UI process the exit code.
        }
        if (Healthy(local))
        {
            if (restart) throw new InvalidOperationException("后台服务由其他程序启动。请从原程序重启服务。");
            return false;
        }
        if (local)
        {
            WaitForServer();
            return false;
        }
        lock (gate)
        {
            if (stopping) return false;
            owned = new OwnedServer();
            return true;
        }
    }

    private void WaitForServer()
    {
        const int startupTimeout = 25000, recoveryTimeout = 90000;
        var clock = Stopwatch.StartNew();
        while (!stopping)
        {
            Thread.Sleep(150);
            int? code = null;
            lock (gate)
            {
                if (stopping) return;
                if (owned != null && owned.Exited) code = owned.SafeExitCode();
                // Large databases can still be recovering after the usual startup
                // window. Only a live process started by this tray gets extra time.
                else if (clock.ElapsedMilliseconds >= (owned != null ? recoveryTimeout : startupTimeout)) break;
            }
            if (code.HasValue)
            {
                // A clean exit may mean another launcher won the race to start the service.
                if (code == 0 && Healthy(false)) { CollectOwnedExit(); return; }
                throw new InvalidOperationException("后台服务启动后立即退出（退出码 " + code + "）。请检查运行环境或本机数据目录权限。");
            }
            if (Healthy(true)) return;
        }
        throw new InvalidOperationException("后台服务未能启动。请检查安装文件和本机数据目录权限。");
    }

    private string Capture(string arguments)
    {
        var info = new ProcessStartInfo(PmicLauncher.Python, PmicLauncher.PythonOptions + arguments) {
            UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = PmicLauncher.Root,
            RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8
        };
        try
        {
            Task<string> output;
            lock (gate)
            {
                if (stopping) return "";
                helper = Process.Start(info);
                output = helper.StandardOutput.ReadToEndAsync();
            }
            if (!output.Wait(5000)) return "";
            lock (gate)
            {
                if (stopping || !helper.WaitForExit(1000) || helper.ExitCode != 0) return "";
            }
            string url = output.Result.Trim();
            string prefix = PmicLauncher.Origin + "/entry#";
            return url.StartsWith(prefix, StringComparison.Ordinal) &&
                Regex.IsMatch(url.Substring(prefix.Length), @"\A[A-Za-z0-9._=-]{1,3500}\z") ? url : "";
        }
        finally { lock (gate) StopHelper(); }
    }

    private string EntryUrl()
    {
        if (PmicLauncher.Port == PmicLauncher.DefaultPort)
        {
            string url = Capture("\"" + PmicLauncher.Script + "\" pmic --print-entry");
            if (url != "") return url;
        }
        // Older launch.py rejects --print-entry. Keep the fallback on the selected origin.
        string code = "import json,sys,urllib.request; sys.path.insert(0,sys.argv[1]); import desk_access; " +
            "op=urllib.request.build_opener(urllib.request.ProxyHandler({})," +
            "type('NoRedirect',(urllib.request.HTTPRedirectHandler,),{'redirect_request':lambda *a:None})); " +
            "h=json.loads(op.open(sys.argv[2]+'/health',timeout=2).read(32769)); " +
            "print(desk_access.desktop_url(sys.argv[2],h) if h.get('service')=='staff-desk-v1' " +
            "and h.get('core')=='aw.core.v1' and h.get('coreOnly') is True " +
            "and h.get('release')=='1.0-pmic' and h.get('edition')=='pmic' " +
            "and h.get('appHash','').lower() in ('',sys.argv[3]) else '')";
        string result = Capture("-c \"" + code + "\" \"" + PmicLauncher.Office + "\" " + PmicLauncher.Origin +
                                " " + PmicLauncher.ComputeAppHash(PmicLauncher.Root));
        if (result == "") throw new InvalidOperationException();
        return result;
    }
}

// The Windows 10 job-list attribute attaches the child at CreateProcess time.
// No interval exists in which killing the tray can leave a detached pythonw.exe.
internal sealed class OwnedServer : IDisposable
{
    private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;
    private const uint CREATE_NO_WINDOW = 0x08000000, EXTENDED_STARTUPINFO_PRESENT = 0x00080000;
    private const int PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D;

    [StructLayout(LayoutKind.Sequential)]
    private struct Limits
    {
        public long ProcessTime, JobTime;
        public uint LimitFlags;
        public UIntPtr WorkingSetMin, WorkingSetMax;
        public uint ActiveProcesses;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
        public ulong ReadOps, WriteOps, OtherOps, ReadBytes, WriteBytes, OtherBytes;
        public UIntPtr ProcessLimit, JobLimit, PeakProcess, PeakJob;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct StartupInfoEx
    {
        public int Size;
        public IntPtr Reserved, Desktop, Title;
        public uint X, Y, Width, Height, Columns, Rows, Fill, Flags;
        public ushort Show, ReservedSize;
        public IntPtr ReservedData, Input, Output, Error, Attributes;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInfo
    {
        public IntPtr Process, Thread;
        public uint ProcessId, ThreadId;
    }
    [DllImport("kernel32.dll", SetLastError = true)] private static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool SetInformationJobObject(IntPtr job, int type, ref Limits info, int size);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, int flags, ref IntPtr bytes);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool UpdateProcThreadAttribute(IntPtr list, int flags, IntPtr key, ref IntPtr value, IntPtr size, IntPtr previous, IntPtr length);
    [DllImport("kernel32.dll")] private static extern void DeleteProcThreadAttributeList(IntPtr list);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CreateProcess(string app, StringBuilder args, IntPtr processAttributes, IntPtr threadAttributes,
        bool inherit, uint flags, IntPtr env, string cwd, ref StartupInfoEx startup, out ProcessInfo info);
    [DllImport("kernel32.dll")] private static extern uint WaitForSingleObject(IntPtr handle, uint ms);
    [DllImport("kernel32.dll")] private static extern bool GetExitCodeProcess(IntPtr handle, out int code);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);

    private IntPtr job, process;
    private EventWaitHandle stopIfIdle;
    internal bool Exited { get { return WaitForSingleObject(process, 0) == 0; } }
    internal int SafeExitCode()
    {
        int code;
        return GetExitCodeProcess(process, out code) ? code : -1;
    }

    internal OwnedServer()
    {
        string eventId = Guid.NewGuid().ToString("N");
        string args = "\"" + PmicLauncher.Server + "\" --pmic";
        if (PmicLauncher.Port != PmicLauncher.DefaultPort)
            args = "-c \"import sys; sys.path.insert(0,sys.argv.pop(1)); import server; server.PMIC_PORT=" +
                   PmicLauncher.Port + "; server.run()\" \"" + PmicLauncher.Office + "\" --pmic";
        var command = new StringBuilder("\"" + PmicLauncher.Python + "\" " + PmicLauncher.PythonOptions + args +
                                        " --tray-stop " + eventId);
        job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw new Win32Exception();
        try
        {
            stopIfIdle = new EventWaitHandle(false, EventResetMode.AutoReset,
                                             @"Local\AW-PMIC-Workbench-Stop-" + eventId);
            var limits = new Limits { LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE };
            if (!SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(limits))) throw new Win32Exception();
            IntPtr bytes = IntPtr.Zero;
            InitializeProcThreadAttributeList(IntPtr.Zero, 1, 0, ref bytes);
            IntPtr list = Marshal.AllocHGlobal(bytes);
            // UpdateProcThreadAttribute retains the address until the list is destroyed.
            // Use a stack local rather than a field in a movable managed object.
            IntPtr jobHandle = job;
            bool initialized = false;
            try
            {
                initialized = InitializeProcThreadAttributeList(list, 1, 0, ref bytes);
                if (!initialized || !UpdateProcThreadAttribute(list, 0, (IntPtr)PROC_THREAD_ATTRIBUTE_JOB_LIST,
                    ref jobHandle, (IntPtr)IntPtr.Size, IntPtr.Zero, IntPtr.Zero)) throw new Win32Exception();
                var startup = new StartupInfoEx { Size = Marshal.SizeOf(typeof(StartupInfoEx)), Attributes = list };
                ProcessInfo child;
                if (!CreateProcess(PmicLauncher.Python, command, IntPtr.Zero, IntPtr.Zero, false,
                    CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT, IntPtr.Zero, PmicLauncher.Office,
                    ref startup, out child)) throw new InvalidOperationException(PmicLauncher.RepairRuntime, new Win32Exception());
                process = child.Process;
                CloseHandle(child.Thread);
            }
            finally
            {
                if (initialized) DeleteProcThreadAttributeList(list);
                Marshal.FreeHGlobal(list);
            }
        }
        catch { Dispose(); throw; }
    }

    // The server checks admission and closes its gate atomically. A new job
    // after /health, a stalled server or an ignored request all leave it alive.
    internal bool StopIfIdle()
    {
        stopIfIdle.Set();
        try { return WaitForSingleObject(process, 6000) == 0; }
        finally { stopIfIdle.Reset(); }
    }

    public void Dispose()
    {
        if (stopIfIdle != null) { stopIfIdle.Dispose(); stopIfIdle = null; }
        if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
        if (process != IntPtr.Zero)
        {
            WaitForSingleObject(process, 3000);
            CloseHandle(process);
            process = IntPtr.Zero;
        }
    }
}
