// Compile with PmicUninstaller.cs, /main:PmicSetup and /resource:payload.zip,AW.PmicPayload.zip.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Windows.Forms;
using Microsoft.Win32;

internal sealed class PmicSetup : PmicDialog
{
    const string Title = "AW PMIC辅助工作台 V1.0 正式版 安装程序";

    private CheckBox Option(int y, string text, bool selected)
    {
        var check = new CheckBox { Text = text, Checked = selected, Bounds = new Rectangle(28, y, 548, 28) };
        Controls.Add(check);
        return check;
    }

    private PmicSetup(string directory, bool autostart, bool registry, bool shortcuts, bool launch)
        : base(Title, "仅为当前 Windows 用户安装，升级时保留本机项目和个人知识库", 440)
    {
        Controls.Add(new Label { Text = "安装位置", AutoSize = true, Location = new Point(25, 102),
            Font = BoldFont });
        var path = new TextBox { Text = directory, Bounds = new Rectangle(28, 133, 443, 30) };
        Controls.Add(path);
        ActionButton("浏览...", 484, 128, 88, Ink).Click += delegate {
            using (var dialog = new FolderBrowserDialog {
                Description = "请选择空目录或原 PMIC 辅助工作台安装目录", SelectedPath = path.Text
            })
                if (dialog.ShowDialog(this) == DialogResult.OK) path.Text = dialog.SelectedPath;
        };
        var desktop = Option(180, "创建桌面快捷方式（PMIC辅助工作台）", shortcuts);
        var menu = Option(213, "创建开始菜单快捷方式", shortcuts);
        var startup = Option(246, "登录 Windows 时自动在后台静默运行（右下角系统托盘可随时开关）", registry && autostart);
        startup.Enabled = registry;
        var openApp = Option(279, "安装完成后立即启动 PMIC辅助工作台", launch);
        var progress = new ProgressBar { Bounds = new Rectangle(28, 326, 544, 10), Style = ProgressBarStyle.Continuous };
        var status = new Label { Text = "准备安装", AutoEllipsis = true,
            TextAlign = ContentAlignment.MiddleLeft, Bounds = new Rectangle(28, 363, 384, 36) };
        Controls.Add(progress);
        Controls.Add(status);
        var install = ActionButton("立即安装", 426, 363, 146, Teal);
        install.BringToFront();
        AcceptButton = install;
        install.Click += delegate {
            string target = path.Text;
            bool makeDesktop = desktop.Checked, makeMenu = menu.Checked;
            bool auto = startup.Checked, open = openApp.Checked;
            RunAction(delegate {
                Install(target, makeDesktop, makeMenu, registry, auto, open, false, ConfirmBusyQuit,
                        delegate(int n, string message) {
                    BeginInvoke(new Action(delegate { progress.Value = n; status.Text = message; }));
                });
            });
        };
        FinishLayout();
    }

    static HashSet<string> Extract(string stage, Action<int, string> progress)
    {
        var names = new HashSet<string>(PmicPackage.Names);
        using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("AW.PmicPayload.zip"))
        using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
        {
            long total = 0;
            int index = 0;
            foreach (ZipArchiveEntry entry in zip.Entries)
            {
                total = checked(total + entry.Length);
                if (!names.Add(entry.FullName) || total > 1024L * 1024 * 1024)
                    throw new InvalidDataException("安装包包含重复路径或超出大小限制。");
                string file = PmicPackage.Member(stage, entry.FullName);
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                using (var input = entry.Open())
                using (var output = new FileStream(file, FileMode.CreateNew, FileAccess.Write))
                {
                    input.CopyTo(output);
                    if (output.Length != entry.Length) throw new InvalidDataException("文件不完整 " + entry.FullName);
                }
                if (++index % 6 == 0) progress(5 + 55 * index / zip.Entries.Count, "正在释放应用程序和运行环境…");
            }
        }
        progress(65, "正在验证文件摘要…");
        if (!names.SetEquals(PmicPackage.Inventory(stage))) throw new InvalidDataException("安装包清单与内容不符。");
        return names;
    }

    static HashSet<string> CheckTarget(string root, HashSet<string> files, out HashSet<string> missing,
                                       bool force, Func<bool> confirmBusy)
    {
        missing = new HashSet<string>(PmicPackage.Names);
        // Old uninstallers (or an in-place cleanup fallback) may still be exiting.
        // Wait only for their lone executable. Never remove an unknown file.
        var clock = Stopwatch.StartNew();
        while (true)
        {
            string[] entries;
            try { entries = Directory.EnumerateFileSystemEntries(root).Take(2).ToArray(); }
            catch (DirectoryNotFoundException) { return new HashSet<string>(PmicPackage.Names); }
            if (entries.Length == 0) return new HashSet<string>(PmicPackage.Names);
            if (entries.Length != 1 || clock.ElapsedMilliseconds >= 3000 || Directory.Exists(entries[0])) break;
            string name = Path.GetFileName(entries[0]);
            if (!PmicPackage.Names.Equals(name, PmicPackage.Uninstaller) &&
                !(name.StartsWith(".aw-pmic-uninstall-", StringComparison.OrdinalIgnoreCase) &&
                  name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))) break;
            PmicPackage.CheckLink(entries[0]);
            System.Threading.Thread.Sleep(100);
        }
        return PmicPackage.Inventory(root, missing, stopRunning: true, allowModified: true,
            force: force, confirmBusy: confirmBusy, preflight: delegate(ISet<string> old) {
                foreach (string name in files)
                {
                    string file = PmicPackage.Member(root, name);
                    if (Directory.Exists(file) || (File.Exists(file) && !old.Contains(name)))
                        throw new IOException("请先移出与安装文件同名的文件或目录 " + name);
                    for (int i = name.IndexOf('/'); i >= 0; i = name.IndexOf('/', i + 1))
                    {
                        string parent = name.Substring(0, i);
                        if (!old.Contains(parent) && File.Exists(Path.Combine(root, parent)))
                            throw new IOException("请先移出与安装目录同名的文件 " + parent);
                    }
                }
            });
    }

    static void Register(string root, bool autostart, long bytes)
    {
        string exe = Path.Combine(root, PmicPackage.Launcher);
        using (var key = Registry.CurrentUser.CreateSubKey(PmicPackage.RunKey))
        {
            if (autostart) key.SetValue(PmicPackage.Id, "\"" + exe + "\" --silent");
            else key.DeleteValue(PmicPackage.Id, false);
        }
        using (var key = Registry.CurrentUser.CreateSubKey(PmicPackage.UninstallKey))
        {
            key.SetValue("DisplayName", PmicPackage.Title);
            key.SetValue("DisplayVersion", "1.0");
            key.SetValue("Publisher", "AW Design Workbench");
            key.SetValue("DisplayIcon", exe);
            key.SetValue("InstallLocation", root);
            key.SetValue("UninstallString", "\"" + Path.Combine(root, PmicPackage.Uninstaller) + "\"");
            key.SetValue("NoModify", 1, RegistryValueKind.DWord);
            key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            key.SetValue("EstimatedSize", (int)((bytes + 1023) / 1024), RegistryValueKind.DWord);
        }
    }

    static void Install(string target, bool desktop, bool menu, bool registry,
                        bool autostart, bool launch, bool force, Func<bool> confirmBusy, Action<int, string> progress)
    {
        bool silent = confirmBusy == null;
        progress(2, "正在检查安装位置…");
        string root = PmicPackage.ValidateDirectory(target);
        var tx = new PmicTransaction(root);
        HashSet<string> old = null;
        tx.Run(delegate {
            var files = Extract(tx.Stage, progress);
            HashSet<string> missing;
            old = CheckTarget(root, files, out missing, force, confirmBusy);
            tx.SnapshotShell(registry, desktop, menu);
            progress(75, "正在安装 PMIC辅助工作台…");
            foreach (string name in old)
                if (!missing.Contains(name)) tx.MoveFile(root, tx.Backup, name);
            foreach (string name in files) tx.MoveFile(tx.Stage, root, name);
            progress(95, "正在应用安装选项…");
            tx.ApplyShell(root, true, delegate {
                if (registry) Register(root, autostart, files.Sum(name => new FileInfo(Path.Combine(root, name)).Length));
            });
        }, silent);

        try { PmicPackage.TrimFolders(root, old); }
        catch (Exception ex) { PmicPackage.Warn("安装已完成，旧目录未能清理。\n" + ex.Message, silent); }
        progress(100, "安装完成");
        if (!launch) return;
        try
        {
            Process.Start(new ProcessStartInfo(Path.Combine(root, PmicPackage.Launcher)) {
                WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true
            }).Dispose();
        }
        catch (Exception ex) { PmicPackage.Warn("安装已完成，自动启动失败。请手动打开工作台。\n" + ex.Message, silent); }
    }

    static bool AutoStart(string[] args, string root, bool registry)
    {
        if (args.Contains("--autostart") && args.Contains("--no-autostart"))
            throw new ArgumentException("不能同时指定 --autostart 和 --no-autostart。");
        if (args.Contains("--no-autostart")) return false;
        // A repair may be restoring the launcher itself. Default on only for a new installation.
        bool existing = File.Exists(Path.Combine(root, PmicPackage.Launcher)) ||
                        File.Exists(Path.Combine(root, PmicPackage.Marker)) ||
                        File.Exists(Path.Combine(root, PmicPackage.Manifest));
        if (!registry) return !existing;
        if (args.Contains("--autostart")) return true;
        using (var previous = Registry.CurrentUser.OpenSubKey(PmicPackage.UninstallKey))
            if (previous == null && !existing) return true;
        using (var key = Registry.CurrentUser.OpenSubKey(PmicPackage.RunKey))
            return key != null && key.GetValue(PmicPackage.Id) != null;
    }

    [STAThread]
    static int Main(string[] args)
    {
        bool silent = args.Contains("--silent-install") || args.Contains("--silent");
        try
        {
            bool registry = !args.Contains("--no-registry");
            string directory = Path.Combine(PmicPackage.Local, "Programs", PmicPackage.Id);
            if (registry && !args.Contains("--dir"))
            {
                using (var key = Registry.CurrentUser.OpenSubKey(PmicPackage.UninstallKey))
                {
                    string previous = key == null ? null : key.GetValue("InstallLocation") as string;
                    if (!String.IsNullOrWhiteSpace(previous)) directory = previous;
                }
            }
            string root = PmicPackage.Parse(args, directory, "--silent-install", "--silent", "--force", "--no-shortcuts",
                "--no-registry", "--autostart", "--no-autostart", "--no-launch");
            bool auto = AutoStart(args, root, registry);
            bool shortcuts = !args.Contains("--no-shortcuts");
            bool launch = !args.Contains("--no-launch");
            if (silent)
            {
                Install(root, shortcuts, shortcuts, registry, auto, launch, args.Contains("--force"), null, delegate { });
            }
            else
            {
                PmicPackage.SetProcessDPIAware();
                Application.EnableVisualStyles();
                Application.Run(new PmicSetup(root, auto, registry, shortcuts, launch));
            }
            return 0;
        }
        catch (Exception ex)
        {
            if (silent) return PmicPackage.Fail(ex);
            MessageBox.Show(ex.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
