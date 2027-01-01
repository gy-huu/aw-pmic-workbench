// Compiled on its own for the uninstaller and alongside PmicSetup.cs for Setup.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: System.Reflection.AssemblyCompany("AW Design Workbench")]
[assembly: System.Reflection.AssemblyProduct("AW PMIC辅助工作台")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]

internal static class PmicPackage
{
    public const string Title = "AW PMIC辅助工作台 V1.0 正式版";
    public const string Id = "AW-PMIC-Workbench";
    public const string Launcher = "PMIC辅助工作台.exe";
    public const string Uninstaller = "卸载PMIC辅助工作台.exe";
    public const string Manifest = "SHA256SUMS.txt";
    public const string Marker = "PMIC_ONLY";
    public const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    public const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\" + Id;
    public static readonly string Local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
    public static readonly string Data = Path.Combine(Local, Id);
    public static readonly StringComparer Names = StringComparer.OrdinalIgnoreCase;
    const int BusyExitCode = 4; // PmicLauncher --quit

    sealed class BusyException : Exception
    {
        public BusyException() : base("检测到后台仍有运行中的 AI 作业，已中止静默升级以保护在途成果。") { }
    }

    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct WIN32_FIND_DATA
    {
        public FileAttributes dwFileAttributes;
        public System.Runtime.InteropServices.ComTypes.FILETIME ftCreationTime, ftLastAccessTime, ftLastWriteTime;
        public uint nFileSizeHigh, nFileSizeLow, dwReserved0, dwReserved1;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string cFileName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string cAlternateFileName;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern IntPtr FindFirstFileW(string path, out WIN32_FIND_DATA data);
    [DllImport("kernel32.dll")]
    static extern bool FindClose(IntPtr handle);
    [DllImport("kernel32.dll")]
    static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern bool QueryFullProcessImageNameW(IntPtr process, uint flags, StringBuilder path, ref uint size);
    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr handle);

    public static string Parse(string[] args, string defaultDir, params string[] options)
    {
        string dir = null;
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "--dir" && dir == null && i + 1 < args.Length) dir = args[++i];
            else if (!options.Contains(args[i])) throw new ArgumentException("参数错误 " + args[i]);
        }
        return ValidateDirectory(dir ?? defaultDir);
    }

    static bool BadPart(string part)
    {
        return part.Length == 0 || part.EndsWith(".") || part.EndsWith(" ") ||
            part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
            Regex.IsMatch(part, @"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)", RegexOptions.IgnoreCase);
    }

    public static string ValidateDirectory(string raw)
    {
        string path = (raw ?? "").Replace('/', '\\').TrimEnd('\\');
        if (!Regex.IsMatch(path, @"^[a-zA-Z]:\\") || path.Substring(3).Split('\\').Any(BadPart))
            throw new ArgumentException("请选择本机磁盘内的独立目录，不能使用盘符根目录、网络路径或相对路径。");
        path = Path.GetFullPath(path);
        DriveType drive = new DriveInfo(Path.GetPathRoot(path)).DriveType;
        if (drive != DriveType.Fixed && drive != DriveType.Removable)
            throw new IOException("请选择本机磁盘上的目录。");
        if ((path + "\\").StartsWith(Data + "\\", StringComparison.OrdinalIgnoreCase) ||
            (Data + "\\").StartsWith(path + "\\", StringComparison.OrdinalIgnoreCase))
            throw new IOException("安装目录不能与本机项目和个人知识库目录重叠。");
        for (var current = new DirectoryInfo(path); current != null; current = current.Parent)
            CheckLink(current.FullName);
        return path;
    }

    public static void CheckLink(string path)
    {
        try
        {
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) == 0) return;
        }
        catch (FileNotFoundException) { return; }
        catch (DirectoryNotFoundException) { return; }

        // OneDrive known folders use IO_REPARSE_TAG_CLOUD through CLOUD_F.
        // Fail closed on every other tag, including non-surrogate AppExecLinks.
        string query = path.Length > Path.GetPathRoot(path).Length ? path.TrimEnd('\\', '/') : path;
        WIN32_FIND_DATA data;
        IntPtr handle = FindFirstFileW(query, out data);
        if (handle != new IntPtr(-1))
        {
            try { if ((data.dwReserved0 & 0xFFFF0FFFu) == 0x9000001Au) return; }
            finally { FindClose(handle); }
        }
        throw new IOException("目录中含有链接或重解析点，请检查 " + path);
    }

    // Applies equally to the embedded archive and to a manifest read back from disk.
    public static string Member(string root, string name)
    {
        if (name.Contains("\\") || name.Split('/').Any(BadPart))
            throw new InvalidDataException("文件清单路径无效 " + name);
        foreach (string part in name.Split('/'))
        {
            root = Path.Combine(root, part);
            CheckLink(root);
        }
        return root;
    }

    public static string Hash(string file)
    {
        using (var sha = SHA256.Create())
        using (var stream = File.OpenRead(file))
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    public static void RetryIo(Action op, int timeoutMs = 5000)
    {
        var clock = Stopwatch.StartNew();
        int delay = 50;
        while (true)
        {
            try { op(); return; }
            catch (Exception ex)
            {
                if (!(ex is IOException || ex is UnauthorizedAccessException)) throw;
                int remaining = timeoutMs - (int)clock.ElapsedMilliseconds;
                if (remaining <= 0) throw;
                Thread.Sleep(Math.Min(delay, remaining));
                delay = Math.Min(500, delay * 2);
            }
        }
    }

    public static void ClearReadOnly(string path)
    {
        CheckLink(path);
        var attributes = File.GetAttributes(path);
        if ((attributes & FileAttributes.ReadOnly) != 0)
            File.SetAttributes(path, attributes & ~FileAttributes.ReadOnly);
    }

    public static void DeleteFile(string path)
    {
        RetryIo(delegate {
            if (File.Exists(path)) ClearReadOnly(path);
            File.Delete(path);
        });
    }

    public static void DeleteEmptyFolder(string path)
    {
        RetryIo(delegate {
            ClearReadOnly(path);
            Directory.Delete(path, false);
        });
    }

    // Used only for private scratch trees and an explicitly confirmed data purge.
    public static void RemoveTree(string path)
    {
        CheckLink(path);
        foreach (string directory in Directory.GetDirectories(path)) RemoveTree(directory);
        foreach (string file in Directory.GetFiles(path)) DeleteFile(file);
        DeleteEmptyFolder(path);
    }

    public static HashSet<string> Inventory(string root, ISet<string> missing = null,
                                            bool stopRunning = false, bool allowModified = false,
                                            bool force = false, Func<bool> confirmBusy = null,
                                            Action<ISet<string>> preflight = null)
    {
        string manifest = Member(root, Manifest);
        string marker = Member(root, Marker);
        if (!File.Exists(manifest) || !File.Exists(marker))
            throw new IOException("此目录不是完整的 PMIC 桌面软件目录，请选择空目录或原安装目录。");
        string[] lines = null;
        RetryIo(delegate {
            const string signature = "aw.pmic.v1"; // server.py requires exact marker bytes.
            if (new FileInfo(marker).Length != signature.Length ||
                Encoding.UTF8.GetString(File.ReadAllBytes(marker)) != signature)
                throw new InvalidDataException("安装目录标记无效。");
            lines = File.ReadAllLines(manifest, new UTF8Encoding(false, true));
        });
        var names = new HashSet<string>(Names) { Manifest };
        var hashes = new Dictionary<string, string>(Names);
        foreach (string line in lines)
        {
            if (line.Length <= 66 || !Regex.IsMatch(line, "^[0-9a-f]{64}  "))
                throw new InvalidDataException("文件摘要清单格式无效。");
            string name = line.Substring(66);
            if (!names.Add(name)) throw new InvalidDataException("文件清单包含重复路径 " + name);
            Member(root, name);
            hashes.Add(name, line.Substring(0, 64));
        }
        if (!names.IsSupersetOf(new[] { Launcher, Uninstaller, Marker, "员工工作台/server.py" }))
            throw new InvalidDataException("文件清单缺少必要的程序文件。");

        // The existing manifest identifies which paths belong to this copy.
        // Reject collisions before disturbing its tray or confirming a force quit.
        if (preflight != null) preflight(names);

        // Verify the executable before asking it to quit. Other members may
        // still be locked by that process until the shutdown has drained.
        if (stopRunning)
        {
            while (true)
            {
                bool launcherIntact = VerifyMember(root, Launcher, hashes[Launcher], missing, allowModified);
                try { Quit(root, launcherIntact, force); break; }
                catch (BusyException)
                {
                    if (force || confirmBusy == null) throw;
                    if (!confirmBusy()) throw new OperationCanceledException();
                    // Recheck the executable and running copy after waiting for the engineer.
                    force = true;
                }
            }
            hashes.Remove(Launcher);
        }
        foreach (var pair in hashes) VerifyMember(root, pair.Key, pair.Value, missing, allowModified);
        return names;
    }

    static bool VerifyMember(string root, string name, string expected, ISet<string> missing, bool allowModified)
    {
        string file = Member(root, name);
        string digest = null;
        RetryIo(delegate {
            try { digest = Hash(file); }
            catch (FileNotFoundException) { if (missing == null) throw; }
            catch (DirectoryNotFoundException) { if (missing == null) throw; }
        });
        if (digest == expected) return true;
        if (digest == null) missing.Add(name);
        else if (!allowModified)
            throw new InvalidDataException("文件摘要校验失败，请先备份并检查 " + name);
        return false;
    }

    static string ProcessPath(Process process)
    {
        try
        {
            using (var module = process.MainModule)
                if (module != null) return module.FileName;
        }
        catch (System.ComponentModel.Win32Exception) { }
        catch (UnauthorizedAccessException) { }

        // MainModule can require more access than a normal user has to an elevated tray.
        const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;
        IntPtr handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, process.Id);
        if (handle == IntPtr.Zero) return null;
        try
        {
            var path = new StringBuilder(32768);
            uint size = (uint)path.Capacity;
            return QueryFullProcessImageNameW(handle, 0, path, ref size) ? path.ToString() : null;
        }
        finally { CloseHandle(handle); }
    }

    static List<Process> TargetProcesses(string root, int self, int session, out bool hasLauncher)
    {
        string prefix = Path.GetFullPath(root).TrimEnd('\\') + "\\";
        string exe = Path.Combine(root, Launcher);
        var result = new List<Process>();
        hasLauncher = false;
        foreach (Process process in Process.GetProcesses())
        {
            try
            {
                string image = process.Id == self ? null : ProcessPath(process);
                if (image != null)
                {
                    string path = Path.GetFullPath(image);
                    if (path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                    {
                        if (Names.Equals(path, exe) && process.SessionId == session) hasLauncher = true;
                        result.Add(process);
                        continue;
                    }
                }
            }
            catch (InvalidOperationException) { }
            catch (System.ComponentModel.Win32Exception) { }
            catch (UnauthorizedAccessException) { }
            catch (NotSupportedException) { }
            catch (ArgumentException) { }
            catch (IOException) { }
            process.Dispose();
        }
        return result;
    }

    static void Quit(string root, bool launcherIntact, bool force)
    {
        int self, session;
        using (Process current = Process.GetCurrentProcess())
        {
            self = current.Id;
            session = current.SessionId;
        }
        var clock = Stopwatch.StartNew();
        const string message = "安装目录内的程序在 10 秒内未能全部退出。请关闭工作台、托盘服务和相关工具后重试。";
        while (true)
        {
            bool hasLauncher;
            var running = TargetProcesses(root, self, session, out hasLauncher);
            if (running.Count == 0) return;
            try
            {
                if (clock.ElapsedMilliseconds >= 10000) throw new IOException(message);
                // The target launcher resolves its own tray, including custom ports.
                if (launcherIntact && hasLauncher)
                {
                    // A busy tray deliberately stays alive. Read the CLI result before waiting for it.
                    using (var stop = Process.Start(new ProcessStartInfo(Path.Combine(root, Launcher),
                            force ? "--quit --force" : "--quit") {
                        WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true
                    }))
                    {
                        int remaining = Math.Max(0, 10000 - (int)clock.ElapsedMilliseconds);
                        if (!stop.WaitForExit(remaining)) throw new IOException(message);
                        if (stop.ExitCode == BusyExitCode) throw new BusyException();
                        if (stop.ExitCode != 0)
                            throw new IOException("后台服务未能退出，请先从托盘退出工作台再重试。");
                    }
                }
                foreach (Process process in running)
                {
                    int remaining = Math.Max(0, 10000 - (int)clock.ElapsedMilliseconds);
                    try
                    {
                        if (!process.WaitForExit(remaining)) throw new IOException(message);
                    }
                    catch (System.ComponentModel.Win32Exception)
                    {
                        // Querying an elevated tray may succeed without SYNCHRONIZE.
                        // Keep the original deadline across every process and retry.
                        try
                        {
                            while (!process.HasExited)
                            {
                                if (clock.ElapsedMilliseconds >= 10000) throw new IOException(message);
                                Thread.Sleep(50);
                            }
                        }
                        catch (System.ComponentModel.Win32Exception) { throw new IOException(message); }
                    }
                }
            }
            finally { foreach (Process process in running) process.Dispose(); }
            // Catch a child created between the initial snapshot and the tray receiving --quit.
        }
    }

    public static void Shortcuts(string root, bool create, IEnumerable<string> links)
    {
        string exe = Path.Combine(root, Launcher);
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        try
        {
            foreach (string path in links)
            {
                CheckLink(path);
                if (!create && !File.Exists(path)) continue;
                dynamic link = shell.CreateShortcut(path);
                try
                {
                    if (create)
                    {
                        link.TargetPath = exe;
                        link.WorkingDirectory = root;
                        link.Description = Title;
                        link.IconLocation = exe + ",0";
                        RetryIo(delegate {
                            Directory.CreateDirectory(Path.GetDirectoryName(path));
                            if (File.Exists(path)) ClearReadOnly(path);
                            link.Save();
                        });
                    }
                    else if (Names.Equals((string)link.TargetPath, exe)) DeleteFile(path);
                }
                finally { Marshal.FinalReleaseComObject(link); }
            }
        }
        finally { Marshal.FinalReleaseComObject(shell); }
    }

    public static void TrimFolders(string root, IEnumerable<string> files)
    {
        var folders = new HashSet<string>(Names);
        foreach (string name in files)
            for (string folder = Path.GetDirectoryName(Path.Combine(root, name));
                 folder != null && folder.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase);
                 folder = Path.GetDirectoryName(folder))
                folders.Add(folder);
        foreach (string folder in folders.OrderByDescending(item => item.Length))
            if (Directory.Exists(folder) && !Directory.EnumerateFileSystemEntries(folder).Any())
                DeleteEmptyFolder(folder);
    }

    public static void Warn(string message, bool silent)
    {
        if (silent)
        {
            byte[] bytes = Encoding.UTF8.GetBytes(message + Environment.NewLine);
            Console.OpenStandardError().Write(bytes, 0, bytes.Length);
        }
        else MessageBox.Show(message, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
    }

    public static int Fail(Exception ex)
    {
        Warn(ex.Message, true);
        return ex is BusyException ? BusyExitCode : 1;
    }
}

// Both setup and removal stage on the installation volume. Record each inverse
// operation separately so one locked file cannot prevent the other restores.
internal sealed class PmicTransaction
{
    readonly Stack<Action> undo = new Stack<Action>();
    readonly List<Action> shellUndo = new List<Action>();
    readonly List<string> links = new List<string>();
    public readonly string Scratch;
    public string Backup { get { return Path.Combine(Scratch, "old"); } }
    public string Stage { get { return Path.Combine(Scratch, "new"); } }

    public PmicTransaction(string root)
    {
        Scratch = Path.Combine(Path.GetDirectoryName(root), ".aw-" + Guid.NewGuid().ToString("N"));
    }

    public void Run(Action operation, bool silent)
    {
        Directory.CreateDirectory(Scratch);
        try { operation(); }
        catch (Exception error)
        {
            var failures = new List<string>();
            foreach (Action restore in undo)
            {
                try { restore(); }
                catch (Exception ex) { failures.Add(ex.Message); }
            }
            if (failures.Count == 0)
            {
                try { PmicPackage.RemoveTree(Scratch); }
                catch (Exception ex) { failures.Add(ex.Message); }
            }
            if (failures.Count != 0)
                throw new IOException(error.Message + "\n回滚或清理未完成，已保留恢复目录 " + Scratch +
                    "\n" + String.Join("\n", failures), error);
            throw;
        }
        // The new files, registration and links have all committed.
        try { PmicPackage.RemoveTree(Scratch); }
        catch (Exception ex) { PmicPackage.Warn("操作已完成，未能清理备份目录 " + Scratch + "\n" + ex.Message, silent); }
    }

    void CreateFolder(string path)
    {
        if (String.IsNullOrEmpty(path)) throw new IOException("无法创建安装目录。");
        if (Directory.Exists(path)) return;
        CreateFolder(Path.GetDirectoryName(path));
        Directory.CreateDirectory(path);
        undo.Push(delegate {
            if (Directory.Exists(path) && !Directory.EnumerateFileSystemEntries(path).Any())
                PmicPackage.DeleteEmptyFolder(path);
        });
    }

    public void MakeWritable(string path)
    {
        var attributes = File.GetAttributes(path);
        if ((attributes & FileAttributes.ReadOnly) == 0) return;
        PmicPackage.RetryIo(() => PmicPackage.ClearReadOnly(path));
        undo.Push(() => PmicPackage.RetryIo(() => File.SetAttributes(path, attributes)));
    }

    public void MoveFile(string source, string destination, string name)
    {
        string from = PmicPackage.Member(source, name);
        string to = PmicPackage.Member(destination, name);
        CreateFolder(Path.GetDirectoryName(to));
        MakeWritable(from);
        PmicPackage.RetryIo(() => File.Move(from, to));
        undo.Push(() => PmicPackage.RetryIo(() => File.Move(to, from)));
    }

    public void MoveDirectory(string source, string destination)
    {
        PmicPackage.RetryIo(() => Directory.Move(source, destination));
        undo.Push(delegate {
            try { PmicPackage.RetryIo(() => Directory.Move(destination, source)); }
            catch (Exception ex) { throw new IOException("个人数据恢复失败，请检查 " + destination + "\n" + ex.Message, ex); }
        });
    }

    // Preserve raw expandable strings and value kinds. Never replace the whole
    // shared Run key, which also contains other applications' preferences.
    void SnapshotKey(string path, bool run)
    {
        using (var key = Registry.CurrentUser.OpenSubKey(path))
        {
            var values = new Dictionary<string, Tuple<object, RegistryValueKind>>(PmicPackage.Names);
            bool existed = key != null;
            if (existed)
                foreach (string name in key.GetValueNames())
                    if (!run || PmicPackage.Names.Equals(name, PmicPackage.Id))
                        values[name] = Tuple.Create(key.GetValue(name, null,
                            RegistryValueOptions.DoNotExpandEnvironmentNames), key.GetValueKind(name));
            shellUndo.Add(delegate {
                if (!existed && !run)
                {
                    Registry.CurrentUser.DeleteSubKey(path, false);
                    return;
                }
                using (var restored = Registry.CurrentUser.CreateSubKey(path))
                {
                    foreach (string name in restored.GetValueNames())
                        if ((!run || PmicPackage.Names.Equals(name, PmicPackage.Id)) && !values.ContainsKey(name))
                            restored.DeleteValue(name, false);
                    foreach (var value in values)
                        restored.SetValue(value.Key, value.Value.Item1, value.Value.Item2);
                }
            });
        }
    }

    public void SnapshotShell(bool registry, bool desktop, bool menu)
    {
        if (registry)
        {
            SnapshotKey(PmicPackage.RunKey, true);
            SnapshotKey(PmicPackage.UninstallKey, false);
        }
        if (desktop) links.Add(ShortcutPath(Environment.SpecialFolder.DesktopDirectory, "PMIC辅助工作台.lnk"));
        if (menu) links.Add(ShortcutPath(Environment.SpecialFolder.Programs, "AW PMIC辅助工作台.lnk"));
        foreach (string path in links)
        {
            PmicPackage.CheckLink(path);
            if (!File.Exists(path))
            {
                shellUndo.Add(() => PmicPackage.DeleteFile(path));
                continue;
            }
            string backup = Path.Combine(Scratch, Path.GetFileName(path));
            var attributes = File.GetAttributes(path);
            PmicPackage.RetryIo(() => File.WriteAllBytes(backup, File.ReadAllBytes(path)));
            shellUndo.Add(() => PmicPackage.RetryIo(delegate {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                if (File.Exists(path)) PmicPackage.ClearReadOnly(path);
                File.Copy(backup, path, true);
                File.SetAttributes(path, attributes);
            }));
        }
    }

    static string ShortcutPath(Environment.SpecialFolder folder, string name)
    {
        string parent = Environment.GetFolderPath(folder, Environment.SpecialFolderOption.DoNotVerify);
        if (String.IsNullOrEmpty(parent)) throw new IOException("无法确定快捷方式目录 " + name);
        return Path.Combine(parent, name);
    }

    public void ApplyShell(string root, bool create, Action registration)
    {
        foreach (var restore in shellUndo) undo.Push(restore);
        registration();
        if (links.Count != 0) PmicPackage.Shortcuts(root, create, links);
    }
}

internal class PmicDialog : Form
{
    protected static readonly Color Teal = Color.FromArgb(20, 99, 86);
    protected static readonly Color Ink = Color.FromArgb(15, 61, 62);
    protected readonly Font BoldFont;
    private readonly Font bodyFont, titleFont;
    private readonly Icon dialogIcon;
    private readonly Bitmap bannerImage;
    private bool busy;

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern int SHDefExtractIconW(string file, int index, uint flags, out IntPtr large, IntPtr small, uint size);
    [DllImport("user32.dll")]
    static extern bool DestroyIcon(IntPtr icon);

    static Icon LoadDialogIcon()
    {
        // ExtractAssociatedIcon returns a single system-sized frame. Request the
        // embedded 256px frame before System.Drawing loses access to the others.
        string file = typeof(PmicDialog).Assembly.Location;
        IntPtr handle;
        if (SHDefExtractIconW(file, 0, 0, out handle, IntPtr.Zero, 256) != 0 || handle == IntPtr.Zero)
            return Icon.ExtractAssociatedIcon(file);
        try
        {
            using (var source = Icon.FromHandle(handle)) return (Icon)source.Clone();
        }
        finally { DestroyIcon(handle); }
    }

    protected PmicDialog(string title, string subtitle, int height)
    {
        SuspendLayout();
        Text = title;
        Icon = dialogIcon = LoadDialogIcon();
        Font = bodyFont = new Font("Microsoft YaHei UI", 10f);
        BoldFont = new Font(bodyFont, FontStyle.Bold);
        titleFont = new Font(bodyFont.FontFamily, 14, FontStyle.Bold);
        ClientSize = new Size(600, height);
        ForeColor = Ink;
        BackColor = Color.White;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        var banner = new Panel { BackColor = Ink, Bounds = new Rectangle(0, 0, 600, 86) };
        using (var logo = new Icon(Icon, 256, 256)) bannerImage = logo.ToBitmap();
        banner.Controls.Add(new PictureBox { Image = bannerImage,
            SizeMode = PictureBoxSizeMode.Zoom, Bounds = new Rectangle(24, 19, 48, 48) });
        banner.Controls.Add(new Label { Text = title, ForeColor = Color.White, AutoSize = true,
            Font = titleFont, Location = new Point(88, 13) });
        banner.Controls.Add(new Label { Text = subtitle, AutoSize = true,
            ForeColor = Color.FromArgb(186, 235, 216), Location = new Point(90, 49) });
        Controls.Add(banner);
        FormClosing += delegate(object sender, FormClosingEventArgs e) { if (busy) e.Cancel = true; };
    }

    protected override void OnLoad(EventArgs e)
    {
        base.OnLoad(e);
        Rectangle area = Screen.FromControl(this).WorkingArea;
        if (Height > area.Height || Width > area.Width)
        {
            AutoScroll = true;
            int extra = Height > area.Height ? SystemInformation.VerticalScrollBarWidth : 0;
            Size = new Size(Math.Min(area.Width, Width + extra), Math.Min(area.Height, Height));
        }
        Left = Math.Max(area.Left, Math.Min(Left, area.Right - Width));
        Top = Math.Max(area.Top, Math.Min(Top, area.Bottom - Height));
    }

    protected override void Dispose(bool disposing)
    {
        bool release = disposing && !IsDisposed;
        base.Dispose(disposing);
        if (release)
        {
            bannerImage.Dispose();
            if (dialogIcon != null) dialogIcon.Dispose();
            titleFont.Dispose();
            BoldFont.Dispose();
            bodyFont.Dispose();
        }
    }

    // Enable DPI scaling only after all labels have inherited the form font.
    protected void FinishLayout()
    {
        AutoScaleDimensions = new SizeF(96F, 96F);
        AutoScaleMode = AutoScaleMode.Dpi;
        ResumeLayout(false);
        PerformLayout();
    }

    protected Button ActionButton(string text, int x, int y, int width, Color color)
    {
        var button = new Button { Text = text, BackColor = color, ForeColor = Color.White,
            FlatStyle = FlatStyle.Flat, Cursor = Cursors.Hand, Bounds = new Rectangle(x, y, width, 36) };
        button.FlatAppearance.BorderSize = 0;
        Controls.Add(button);
        return button;
    }

    protected bool ConfirmBusyQuit()
    {
        if (InvokeRequired) return (bool)Invoke(new Func<bool>(ConfirmBusyQuit));
        return MessageBox.Show(this, "检测到当前仍有 AI 作业正在运行或等待落库，此时停止服务将中断当前任务。\n\n是否仍要强制继续？",
            Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
    }

    protected void RunAction(Action action)
    {
        busy = true;
        Enabled = false;
        var thread = new Thread(new ThreadStart(delegate {
            Exception failure = null;
            try { action(); }
            catch (Exception ex) { failure = ex; }
            BeginInvoke(new Action(delegate {
                busy = false;
                Enabled = true;
                if (failure == null || failure is OperationCanceledException) Close();
                else MessageBox.Show(this, failure.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
            }));
        }));
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
    }
}

internal sealed class PmicUninstaller : PmicDialog
{
    private PmicUninstaller(string root, bool registry, bool shortcuts)
        : base("卸载 " + PmicPackage.Title, "移除本机应用、快捷方式和登录启动项", 330)
    {
        Controls.Add(new Label { Text = "确定卸载 PMIC辅助工作台？", AutoSize = true,
            Font = BoldFont, Location = new Point(26, 108) });
        Controls.Add(new Label { Text = root, AutoEllipsis = true, UseMnemonic = false,
            Bounds = new Rectangle(26, 140, 548, 27) });
        var purge = new CheckBox { Checked = false, ForeColor = Color.FromArgb(153, 62, 31),
            Text = "同时删除本机项目与个人知识库数据（谨慎勾选）\r\n%LOCALAPPDATA%\\AW-PMIC-Workbench",
            Bounds = new Rectangle(28, 177, 550, 56) };
        Controls.Add(purge);
        var cancel = ActionButton("取消", 330, 267, 100, Teal);
        CancelButton = cancel;
        cancel.Click += delegate { Close(); };
        ActionButton("确认卸载", 444, 267, 130, Ink).Click += delegate {
            bool removeData = purge.Checked;
            if (removeData && MessageBox.Show(this, "本机项目与个人知识库将永久删除，确定继续吗？",
                Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2)
                != DialogResult.Yes) return;
            RunAction(delegate { Remove(root, registry, shortcuts, removeData, false, ConfirmBusyQuit); });
        };
        FinishLayout();
    }

    static void EnsureDataIdle()
    {
        const string busy = "本机数据可能仍在使用。请先关闭其他 PMIC 工作台（包括便携版）和托盘服务，再重试卸载。";
        int session;
        using (var current = Process.GetCurrentProcess()) session = current.SessionId;
        var launchers = Process.GetProcessesByName(Path.GetFileNameWithoutExtension(PmicPackage.Launcher));
        try
        {
            foreach (var process in launchers)
            {
                try { if (process.SessionId == session && !process.HasExited) throw new IOException(busy); }
                catch (InvalidOperationException) { } // Process exited during enumeration.
                catch (System.ComponentModel.Win32Exception ex) { throw new IOException(busy, ex); }
            }
        }
        finally { foreach (var process in launchers) process.Dispose(); }

        // A portable server may not keep a database connection open while idle.
        using (var client = new TcpClient())
        {
            try
            {
                var request = client.BeginConnect(IPAddress.Loopback, 18746, null, null);
                using (var done = request.AsyncWaitHandle)
                {
                    if (!done.WaitOne(2500)) throw new IOException(busy);
                    client.EndConnect(request);
                }
                throw new IOException(busy);
            }
            catch (SocketException ex)
            {
                if (ex.SocketErrorCode != SocketError.ConnectionRefused) throw new IOException(busy, ex);
            }
        }
        EnsureDatabaseFilesIdle(PmicPackage.Data, busy);
    }

    static void EnsureDatabaseFilesIdle(string data, string busy)
    {
        PmicPackage.CheckLink(data);
        foreach (string name in new[] { "core/core.sqlite3", "core/design.sqlite3", "team.sqlite3" })
        {
            string database = PmicPackage.Member(data, name);
            try { using (File.Open(database, FileMode.Open, FileAccess.Read, FileShare.None)) { } }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
            catch (IOException ex) { throw new IOException(busy, ex); }
            catch (UnauthorizedAccessException ex) { throw new IOException(busy, ex); }
        }
    }

    static void Unregister(string root)
    {
        using (var run = Registry.CurrentUser.OpenSubKey(PmicPackage.RunKey, true))
            if (run != null && PmicPackage.Names.Equals(run.GetValue(PmicPackage.Id) as string,
                    "\"" + Path.Combine(root, PmicPackage.Launcher) + "\" --silent"))
                run.DeleteValue(PmicPackage.Id, false);
        using (var key = Registry.CurrentUser.OpenSubKey(PmicPackage.UninstallKey))
            if (key != null && PmicPackage.Names.Equals(key.GetValue("InstallLocation") as string, root))
                Registry.CurrentUser.DeleteSubKey(PmicPackage.UninstallKey, false);
    }

    static void Remove(string root, bool registry, bool shortcuts, bool removeData, bool force, Func<bool> confirmBusy)
    {
        bool silent = confirmBusy == null;
        // A shell may start the uninstaller with the target as its working directory.
        if ((Environment.CurrentDirectory.TrimEnd('\\') + "\\").StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase))
            Environment.CurrentDirectory = Environment.SystemDirectory;
        var missing = new HashSet<string>(PmicPackage.Names);
        var files = PmicPackage.Inventory(root, missing, stopRunning: true, allowModified: true,
                                          force: force, confirmBusy: confirmBusy);
        if (removeData) EnsureDataIdle();
        string dataBackup = null;
        bool removeSelf = files.Remove(PmicPackage.Uninstaller) && !missing.Contains(PmicPackage.Uninstaller);
        var tx = new PmicTransaction(root);
        tx.Run(delegate {
            tx.SnapshotShell(registry, shortcuts, shortcuts);
            // Leave the manifest and marker available until all other files have moved.
            files.Remove(PmicPackage.Manifest);
            files.Remove(PmicPackage.Marker);
            foreach (string name in files)
                if (!missing.Contains(name)) tx.MoveFile(root, tx.Backup, name);
            tx.MoveFile(root, tx.Backup, PmicPackage.Marker);
            tx.MoveFile(root, tx.Backup, PmicPackage.Manifest);
            if (removeData && Directory.Exists(PmicPackage.Data))
            {
                EnsureDataIdle();
                dataBackup = Path.Combine(PmicPackage.Local, ".aw-pmic-data-" + Guid.NewGuid().ToString("N"));
                tx.MoveDirectory(PmicPackage.Data, dataBackup);
            }
            tx.ApplyShell(root, false, delegate { if (registry) Unregister(root); });
            if (removeSelf) tx.MakeWritable(Path.Combine(root, PmicPackage.Uninstaller));
        }, silent);
        string cleanup = removeSelf ? MoveUninstaller(root) : null;
        try
        {
            PmicPackage.TrimFolders(root, files);
            if (Directory.Exists(root) && !Directory.EnumerateFileSystemEntries(root).Any())
                PmicPackage.DeleteEmptyFolder(root);
        }
        catch (Exception ex) { PmicPackage.Warn("卸载已完成，空目录未能清理。\n" + ex.Message, silent); }
        if (cleanup != null)
        {
            try { ScheduleCleanup(root, cleanup); }
            catch (Exception ex) { PmicPackage.Warn("卸载已完成，请手动删除卸载程序 " + cleanup + "\n" + ex.Message, silent); }
        }
        if (dataBackup != null)
        {
            try { PmicPackage.RemoveTree(dataBackup); }
            catch (Exception ex) { PmicPackage.Warn("卸载已完成，部分个人数据仍保留在 " + dataBackup + "\n" + ex.Message, silent); }
        }
    }

    // A running image can be renamed on its volume. Release the installation
    // name synchronously so an immediate reinstall need not wait for PowerShell.
    static string MoveUninstaller(string root)
    {
        string source = Path.Combine(root, PmicPackage.Uninstaller);
        foreach (string directory in new[] { Path.GetDirectoryName(root), Path.GetTempPath() })
        {
            if (!PmicPackage.Names.Equals(Path.GetPathRoot(directory), Path.GetPathRoot(root)) ||
                (directory.TrimEnd('\\') + "\\").StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase)) continue;
            try
            {
                PmicPackage.CheckLink(directory);
                string target = Path.Combine(directory, ".aw-pmic-uninstall-" + Guid.NewGuid().ToString("N") + ".exe");
                File.Move(source, target);
                return target;
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        return source;
    }

    // Only remove the locked executable and an empty folder, and leave a new install alone.
    // Keep paths in the environment and use cmdlets available in ConstrainedLanguage.
    const string CleanupCommand =
        "Wait-Process -Id $env:AW_PMIC_PID -ErrorAction SilentlyContinue; " +
        "if ($env:AW_PMIC_ROOT) { $manifest = Join-Path $env:AW_PMIC_ROOT 'SHA256SUMS.txt' }; " +
        "for ($i = 0; $i -lt 25; $i++) { try { " +
        "if ($env:AW_PMIC_ROOT -and (Test-Path -LiteralPath $manifest -ErrorAction Stop)) { break }; " +
        "if (Test-Path -LiteralPath $env:AW_PMIC_REMOVE -PathType Leaf -ErrorAction Stop) { " +
        "Remove-Item -LiteralPath $env:AW_PMIC_REMOVE -Force -ErrorAction Stop }; " +
        "if ($env:AW_PMIC_ROOT -and @(Get-ChildItem -LiteralPath $env:AW_PMIC_ROOT -Force -ErrorAction Stop).Count -eq 0) { " +
        "Remove-Item -LiteralPath $env:AW_PMIC_ROOT -Force -ErrorAction Stop }; break " +
        "} catch { Start-Sleep -Milliseconds 200 } }";

    // Expand the paths after cmd parses the loop, including any literal %i in a folder name.
    const string CleanupFallback =
        "/d /q /e:on /v:on /c for /l %i in (1,1,25) do (" +
        "(if defined AW_PMIC_ROOT if exist \"!AW_PMIC_ROOT!\\SHA256SUMS.txt\" exit /b 0) & " +
        "(if exist \"!AW_PMIC_REMOVE!\\\" exit /b 1) & " +
        "del /f /q \"!AW_PMIC_REMOVE!\" 2>nul & " +
        "(if not exist \"!AW_PMIC_REMOVE!\" (if defined AW_PMIC_ROOT rd \"!AW_PMIC_ROOT!\" 2>nul & exit /b 0)) & " +
        "ping.exe -n 2 127.0.0.1 >nul 2>nul)";

    static void ScheduleCleanup(string root, string file)
    {
        var cleanup = new ProcessStartInfo(
            Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
            "-NoProfile -NonInteractive -WindowStyle Hidden -Command \"" + CleanupCommand + "\"") {
            CreateNoWindow = true, UseShellExecute = false, WindowStyle = ProcessWindowStyle.Hidden,
            WorkingDirectory = Environment.SystemDirectory
        };
        cleanup.EnvironmentVariables["AW_PMIC_REMOVE"] = file;
        // Once moved, cleanup must never inspect or delete a newly installed directory.
        if (PmicPackage.Names.Equals(file, Path.Combine(root, PmicPackage.Uninstaller)))
            cleanup.EnvironmentVariables["AW_PMIC_ROOT"] = root;
        else cleanup.EnvironmentVariables.Remove("AW_PMIC_ROOT");
        using (var current = Process.GetCurrentProcess()) cleanup.EnvironmentVariables["AW_PMIC_PID"] = current.Id.ToString();
        using (StartCleanup(cleanup)) { }
    }

    static Process StartCleanup(ProcessStartInfo cleanup)
    {
        try { return Process.Start(cleanup); }
        catch (Exception)
        {
            cleanup.FileName = Path.Combine(Environment.SystemDirectory, "cmd.exe");
            cleanup.Arguments = CleanupFallback;
            return Process.Start(cleanup);
        }
    }

    [STAThread]
    static int Main(string[] args)
    {
        bool silent = args.Contains("--silent-uninstall") || args.Contains("--silent");
        try
        {
            string root = PmicPackage.Parse(args, AppDomain.CurrentDomain.BaseDirectory,
                "--silent-uninstall", "--silent", "--force", "--no-registry", "--no-shortcuts");
            bool registry = !args.Contains("--no-registry");
            bool shortcuts = !args.Contains("--no-shortcuts");
            if (silent) Remove(root, registry, shortcuts, false, args.Contains("--force"), null);
            else
            {
                PmicPackage.SetProcessDPIAware();
                Application.EnableVisualStyles();
                Application.Run(new PmicUninstaller(root, registry, shortcuts));
            }
            return 0;
        }
        catch (Exception ex)
        {
            if (silent) return PmicPackage.Fail(ex);
            MessageBox.Show(ex.Message, PmicPackage.Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
