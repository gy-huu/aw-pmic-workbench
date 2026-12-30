using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("AW PMIC辅助工作台 · AI 技能管理")]
[assembly: System.Reflection.AssemblyCompany("AW Design Workbench")]
[assembly: System.Reflection.AssemblyProduct("AW PMIC辅助工作台")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]

internal sealed class AiSkillInstallerGui : Form
{
    [DllImport("user32.dll")]
    private static extern bool SetProcessDPIAware();

    private static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    private static readonly Color Teal = Color.FromArgb(20, 99, 86);
    private const string ConflictStatus = "存在冲突（点击查看或手动清理）";
    private readonly ListView table = new ListView();
    private readonly Label feedback = new Label();
    private readonly Font bodyFont, titleFont;
    private readonly Icon dialogIcon;
    private string workspace = null;
    private bool busy;

    // The Python installer owns all destination selection, validation and file operations.
    private sealed class Target
    {
        public string tool { get; set; }
        public string path { get; set; }
        public bool toolExists { get; set; }
        public string status { get; set; }
        public string detail { get; set; }
    }

    private sealed class Receipt
    {
        public bool ok { get; set; }
        public string error { get; set; }
        public Target[] targets { get; set; }
    }

    private static void CheckPackage(bool bundled)
    {
        string manifest = Path.Combine(Root, "SHA256SUMS.txt");
        bool hasRuntime = Directory.Exists(Path.Combine(Root, "runtime"));
        if (!hasRuntime && !File.Exists(manifest)) return; // Source checkout.
        if (!File.Exists(manifest))
            throw new InvalidDataException("缺少 SHA256SUMS.txt，请修复安装。");
        string marker = Path.Combine(Root, "PMIC_ONLY");
        const string signature = "aw.pmic.v1"; // server.py requires exact marker bytes.
        if (!File.Exists(marker) || new FileInfo(marker).Length != signature.Length ||
            Encoding.UTF8.GetString(File.ReadAllBytes(marker)) != signature)
            throw new InvalidDataException("PMIC_ONLY 标记缺失或无效，请修复安装。");
        if (!bundled)
            throw new InvalidDataException(@"缺少 runtime\pythonw.exe，请修复安装。");

        // Require the entire installer payload even if a manifest line was removed.
        var required = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            "runtime/pythonw.exe", "runtime/python312.dll", "runtime/python312._pth", "runtime/python312.zip",
            "PMIC_ONLY", "安装AI技能.py", "ai-skills/pmic-workbench/SKILL.md",
            "ai-skills/pmic-workbench/references/data_contracts.md", "EDA导出工具/README.md",
            "EDA导出工具/virtuoso_export.il", "EDA导出工具/virtuoso_to_aw.py", "EDA导出工具/spectre_to_aw_csv.py",
            "EDA导出工具/模板/原理图与版图标准模板.geometry.json", "EDA导出工具/模板/仿真波形标准模板.csv"
        };
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "SHA256SUMS.txt" };
        using (var sha = SHA256.Create())
        {
            foreach (string line in File.ReadLines(manifest, new UTF8Encoding(false, true)))
            {
                if (line.Length <= 66 || !Regex.IsMatch(line, "^[0-9a-fA-F]{64}  "))
                    throw new InvalidDataException("SHA256SUMS.txt 格式无效，请修复安装。");
                string name = line.Substring(66);
                foreach (string part in name.Split('/'))
                    if (part.Length == 0 || part.EndsWith(".") || part.EndsWith(" ") ||
                        part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
                        Regex.IsMatch(part, @"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)", RegexOptions.IgnoreCase))
                        throw new InvalidDataException("SHA256SUMS.txt 路径无效，请修复安装。");
                if (!seen.Add(name))
                    throw new InvalidDataException("SHA256SUMS.txt 路径重复，请修复安装。");
                if (!required.Contains(name) && !name.StartsWith("runtime/", StringComparison.OrdinalIgnoreCase) &&
                    !name.StartsWith("ai-skills/pmic-workbench/", StringComparison.OrdinalIgnoreCase) &&
                    !name.StartsWith("EDA导出工具/", StringComparison.OrdinalIgnoreCase)) continue;
                string path = Path.Combine(Root, name);
                if (!File.Exists(path)) throw new InvalidDataException("文件缺失，请修复安装 " + name);
                using (var stream = File.OpenRead(path))
                {
                    string digest = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "");
                    if (!line.StartsWith(digest, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("文件摘要不匹配，请修复安装 " + name);
                }
            }
        }
        foreach (string name in required)
            if (!seen.Contains(name)) throw new InvalidDataException("清单缺项，请修复安装 " + name);
    }

    private static Target[] RunInstaller(string action, string directory, bool diagnose = false)
    {
        string python = Path.Combine(Root, @"runtime\pythonw.exe");
        bool bundled = File.Exists(python);
        CheckPackage(bundled);
        if (!bundled)
            python = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                  @"Programs\Python\Python312\pythonw.exe");
        string script = Path.Combine(Root, "安装AI技能.py");
        if (!File.Exists(python) || !File.Exists(script))
            throw new FileNotFoundException("缺少 pythonw.exe 或 安装AI技能.py，请重新安装工作台。");

        string options = "-I -B -X utf8 ";
        var info = new ProcessStartInfo(python, options + "\"" + script + "\" " + action + " --json")
        {
            WorkingDirectory = directory, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8,
            RedirectStandardError = true, StandardErrorEncoding = Encoding.UTF8
        };
        info.EnvironmentVariables.Remove("PYTHONPATH");
        info.EnvironmentVariables.Remove("PYTHONHOME");
        info.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        // Headless checks should never depend on personal client directories.
        if (diagnose)
        {
            info.EnvironmentVariables["USERPROFILE"] = Root;
            info.EnvironmentVariables["AW_PMIC_SKILL_DIAGNOSE"] = "1";
        }
        using (Process child = Process.Start(info))
        {
            Task<string> errors = child.StandardError.ReadToEndAsync();
            Task<string> stdout = child.StandardOutput.ReadToEndAsync();
            if (!child.WaitForExit(45000))
            {
                try { child.Kill(); }
                catch (InvalidOperationException) { } // Exited between WaitForExit and Kill.
                throw new TimeoutException("技能安装器运行超时（45 秒），请检查文件权限并刷新状态。");
            }
            string output = stdout.GetAwaiter().GetResult();
            string details = errors.GetAwaiter().GetResult().Trim();
            Receipt result;
            try { result = new JavaScriptSerializer().Deserialize<Receipt>(output); }
            catch (Exception ex)
            {
                throw new InvalidOperationException(details.Length > 0 ? details : "技能安装器没有返回有效结果。", ex);
            }
            if (result == null || !result.ok || result.targets == null || child.ExitCode != 0)
            {
                if (result != null && !String.IsNullOrEmpty(result.error)) details = result.error;
                throw new InvalidOperationException(details.Length > 0 ? details : "技能安装器没有返回有效结果。");
            }
            return result.targets;
        }
    }

    private AiSkillInstallerGui()
    {
        SuspendLayout();
        Text = "AW PMIC辅助工作台 V1.0 · AI 技能管理";
        Icon = dialogIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Font = bodyFont = new Font("Microsoft YaHei UI", 9.5f);
        titleFont = new Font(bodyFont.FontFamily, 17, FontStyle.Bold);
        ClientSize = new Size(660, 440);
        BackColor = Color.FromArgb(246, 249, 248);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;

        Controls.Add(new Label {
            Text = "AI 技能管理", ForeColor = Teal, Font = titleFont,
            Bounds = new Rectangle(20, 16, 300, 36)
        });
        Controls.Add(new Label {
            Text = "pmic-workbench     /     本机离线安装", ForeColor = Color.SlateGray,
            TextAlign = ContentAlignment.MiddleRight, Bounds = new Rectangle(320, 17, 316, 36)
        });

        table.Bounds = new Rectangle(24, 68, 612, 164);
        table.View = View.Details;
        table.FullRowSelect = true;
        table.MultiSelect = false;
        table.ShowItemToolTips = true;
        table.SelectedIndexChanged += delegate {
            if (!busy && table.SelectedItems.Count == 1) feedback.Text = table.SelectedItems[0].ToolTipText;
        };
        table.HeaderStyle = ColumnHeaderStyle.Nonclickable;
        table.BorderStyle = BorderStyle.FixedSingle;
        table.Columns.Add("客户端", 158);
        table.Columns.Add("技能状态", 110);
        table.Columns.Add("安装位置", -2);
        Controls.Add(table);
        feedback.Bounds = new Rectangle(24, 238, 612, 42);
        feedback.AutoEllipsis = true;
        feedback.TextAlign = ContentAlignment.MiddleLeft;
        feedback.ForeColor = Teal;
        Controls.Add(feedback);

        AddButton("一键安装 / 更新到本机 AI 客户端", 24, 292, 322,
                  delegate { RefreshStatus("--install"); }, true);
        AddButton("安装到指定工程目录...", 356, 292, 280, ChooseProject);
        AddButton("卸载已安装的技能", 24, 360, 190, ConfirmRemoval);
        AddButton("打开 AI 接入指南", 268, 360, 190, OpenGuide);
        AddButton("刷新状态", 468, 360, 168, delegate { RefreshStatus("--detect"); });
        table.Resize += delegate { ResizeColumns(); };
        Shown += delegate { ResizeColumns(); RefreshStatus("--detect"); };
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (busy && e.CloseReason == CloseReason.UserClosing) e.Cancel = true;
        };
        AutoScaleDimensions = new SizeF(96F, 96F);
        AutoScaleMode = AutoScaleMode.Dpi;
        ResumeLayout(false);
        PerformLayout();
    }

    private void ResizeColumns()
    {
        table.Columns[0].Width = table.ClientSize.Width * 26 / 100;
        int statusWidth = table.ClientSize.Width * 18 / 100;
        foreach (ListViewItem row in table.Items)
            if (row.SubItems[1].Text == ConflictStatus)
                statusWidth = Math.Max(statusWidth, TextRenderer.MeasureText(ConflictStatus, table.Font).Width + 8);
        table.Columns[1].Width = statusWidth;
        table.Columns[2].Width = -2;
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
            if (dialogIcon != null) dialogIcon.Dispose();
            titleFont.Dispose();
            bodyFont.Dispose();
        }
    }

    private void AddButton(string text, int x, int y, int width, EventHandler click, bool primary = false)
    {
        Button button = new Button {
            Text = text, Bounds = new Rectangle(x, y, width, 46), FlatStyle = FlatStyle.Flat,
            BackColor = primary ? Teal : Color.White, ForeColor = primary ? Color.White : Teal,
            Cursor = Cursors.Hand
        };
        button.FlatAppearance.BorderColor = primary ? Teal : Color.FromArgb(194, 213, 209);
        button.Click += click;
        Controls.Add(button);
    }

    private static string WorkspaceArg(string path)
    {
        // Protect the closing quote when a drive root ends with a backslash.
        return path.EndsWith("\\") ? path + "\\" : path;
    }

    private void ChooseProject(object sender, EventArgs e)
    {
        using (var picker = new FolderBrowserDialog { Description = "选择工程根目录，技能将安装到 .agents\\skills" })
        {
            if (picker.ShowDialog(this) != DialogResult.OK) return;
            RefreshStatus("--install", picker.SelectedPath);
        }
    }

    private void ConfirmRemoval(object sender, EventArgs e)
    {
        string message = workspace == null
            ? "卸载本机 AI 客户端中由本安装器管理的 pmic-workbench 技能？"
            : "卸载下列工程中由本安装器管理的 pmic-workbench 技能？\n\n" + workspace;
        if (MessageBox.Show(this, message, "确认卸载技能", MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
                            MessageBoxDefaultButton.Button2) == DialogResult.Yes)
            RefreshStatus("--uninstall");
    }

    private void OpenGuide(object sender, EventArgs e)
    {
        try
        {
            string guide = Path.Combine(Root, "AI接入与协作指南.md");
            if (!File.Exists(guide)) throw new FileNotFoundException("未找到 AI接入与协作指南.md。");
            using (Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "notepad.exe"),
                                                      "\"" + guide + "\"") { UseShellExecute = false })) { }
        }
        catch (Exception ex) { MessageBox.Show(this, ex.Message, "无法打开指南"); }
    }

    private void AddTarget(Target target)
    {
        string tool = target.tool == "workspace" ? "工程目录" : target.tool == "Claude" ? "Claude Code" :
                      target.tool == "Gemini" ? "Gemini / Antigravity" : target.tool;
        Color color = Color.SlateGray;
        string state;
        switch (target.status)
        {
            case "installed": state = "已安装"; color = Teal; break;
            case "outdated": state = "可更新"; color = Color.DarkGoldenrod; break;
            case "incomplete": state = "需修复"; color = Color.Firebrick; break;
            case "conflict": state = ConflictStatus; color = Color.Firebrick; break;
            case "empty":
            case "absent":
                state = target.tool != "workspace" && !target.toolExists ? "未发现客户端" : "未安装";
                break;
            default: state = "状态未知"; break;
        }
        var row = new ListViewItem(new[] { tool, state, target.path }) {
            ToolTipText = String.IsNullOrEmpty(target.detail) ? target.path : target.detail + "\r\n" + target.path,
            UseItemStyleForSubItems = false
        };
        row.SubItems[1].ForeColor = color;
        row.SubItems[1].BackColor = Color.FromArgb(241, 246, 245);
        table.Items.Add(row);
    }

    private async void RefreshStatus(string action, string project = null)
    {
        if (busy) return;
        busy = true;
        foreach (Control control in Controls) if (control is Button) control.Enabled = false;
        UseWaitCursor = true;
        feedback.Text = action == "--detect" ? "正在检查技能文件…" : "正在处理，请稍候…";
        string error = null;
        try
        {
            // A one-click client install always leaves project mode.
            string directory = action == "--install" ? project : workspace;
            string location = directory == null ? "" : " --workspace \"" + WorkspaceArg(directory) + "\"";
            if (action != "--detect")
            {
                try { await Task.Run(() => RunInstaller(action + location, directory ?? Root)); }
                catch (Exception ex) { error = ex.Message; }
                if (IsDisposed) return;
            }
            // A failed write can still have useful per-client diagnostics. Switch the
            // removal target and the visible rows together only after detection succeeds.
            Target[] targets = await Task.Run(() => RunInstaller("--detect" + location, directory ?? Root));
            if (IsDisposed) return;
            workspace = directory;
            table.Items.Clear();
            foreach (Target target in targets) AddTarget(target);
            ResizeColumns();
            if (error == null)
                feedback.Text = action == "--detect" ? "将鼠标悬停在对应行可查看完整路径。" :
                    action == "--uninstall" ? "卸载完成。请刷新客户端技能列表。" :
                    "安装完成。请刷新客户端技能列表，或重新打开会话。";
        }
        catch (Exception ex)
        {
            error = error ?? ex.Message;
        }
        finally
        {
            if (!IsDisposed)
            {
                UseWaitCursor = false;
                foreach (Control control in Controls) if (control is Button) control.Enabled = true;
                busy = false;
            }
        }
        if (!IsDisposed && error != null)
        {
            feedback.Text = "操作未完成，点击对应行可查看详情。";
            MessageBox.Show(this, error, "AI 技能管理", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--diagnose")
        {
            try
            {
                if (RunInstaller("--detect", Root, true).Length != 4)
                    throw new InvalidDataException("技能检测未返回全部四个目标。");
                Console.WriteLine("AW PMIC AI Skills ready V1.0");
                return 0;
            }
            catch (Exception ex)
            {
                byte[] message = Encoding.UTF8.GetBytes(ex.Message + Environment.NewLine);
                Console.OpenStandardError().Write(message, 0, message.Length);
                return 1;
            }
        }
        if (args.Length != 0) return 2;
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new AiSkillInstallerGui());
        return 0;
    }
}
