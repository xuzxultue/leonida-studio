// Leonida Studio installer and uninstaller (one source; UNINSTALL builds the uninstaller).
// Per-user install: %LOCALAPPDATA%\Programs\Leonida Studio, no admin rights needed.
// Build: tools\build_release.py (csc.exe from the .NET Framework that ships with Windows).
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Leonida Studio Setup")]
[assembly: AssemblyProduct("Leonida Studio")]
[assembly: AssemblyVersion(LeonidaSetup.Info.Version + ".0")]

namespace LeonidaSetup
{
    static class Info
    {
        public const string Version = "1.0.0"; // set by tools/build_release.py
        public const string Name = "Leonida Studio";
        public const string Key = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\LeonidaStudio";
        public static string DefaultDir { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", Name); } }
        public static string DataDir { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), Name); } }
        public static string StartMenu { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Name + ".lnk"); } }
        public static string Desktop { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), Name + ".lnk"); } }
    }

    static class Ui
    {
        public static readonly Color Bg = Color.FromArgb(13, 14, 18), Panel = Color.FromArgb(25, 26, 34), Line = Color.FromArgb(48, 50, 62),
            Txt = Color.FromArgb(236, 238, 244), Dim = Color.FromArgb(138, 142, 162), Acc = Color.FromArgb(255, 61, 139);
        [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr h, int a, ref int v, int s);
        public static void DarkTitle(Form f) { try { int on = 1; DwmSetWindowAttribute(f.Handle, 20, ref on, 4); } catch { } }
        public static Font Display(float size) {
            foreach (var n in new[] { "Bahnschrift SemiBold Condensed", "Bahnschrift", "Segoe UI Semibold" }) {
                var f = new Font(n, size, FontStyle.Bold); if (f.Name == n) return f;
            }
            return new Font("Segoe UI", size, FontStyle.Bold);
        }
        public static Label Text(Control parent, string s, int x, int y, int w, int h, Font font, Color c) {
            var l = new Label { Text = s, Left = x, Top = y, Width = w, Height = h, Font = font, ForeColor = c, BackColor = Color.Transparent };
            parent.Controls.Add(l); return l;
        }
        public static Button Btn(Control parent, string s, int x, int y, int w, bool primary) {
            var b = new Button { Text = s, Left = x, Top = y, Width = w, Height = 38, FlatStyle = FlatStyle.Flat, Font = new Font("Segoe UI", 10f, primary ? FontStyle.Bold : FontStyle.Regular),
                ForeColor = primary ? Color.White : Txt, BackColor = primary ? Acc : Panel, Cursor = Cursors.Hand };
            b.FlatAppearance.BorderColor = primary ? Acc : Line; b.FlatAppearance.BorderSize = 1;
            parent.Controls.Add(b); return b;
        }
        public static CheckBox Check(Control parent, string s, int x, int y, int w, bool on) {
            var c = new CheckBox { Text = s, Left = x, Top = y, Width = w, Height = 24, Checked = on, ForeColor = Txt, Font = new Font("Segoe UI", 9.5f), BackColor = Color.Transparent, Cursor = Cursors.Hand };
            parent.Controls.Add(c); return c;
        }
        public static Form Window(string title, int w, int h) {
            var f = new Form { Text = title, ClientSize = new Size(w, h), FormBorderStyle = FormBorderStyle.FixedSingle, MaximizeBox = false, StartPosition = FormStartPosition.CenterScreen,
                BackColor = Bg, ForeColor = Txt, Font = new Font("Segoe UI", 9.5f) };
            try { f.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            f.HandleCreated += (s, e) => DarkTitle(f);
            var accent = new Panel { Left = 0, Top = 0, Width = w, Height = 4, BackColor = Acc }; f.Controls.Add(accent);
            return f;
        }
        public static void Header(Form f, string sub) {
            var pic = new PictureBox { Left = 34, Top = 34, Width = 56, Height = 56, SizeMode = PictureBoxSizeMode.Zoom, BackColor = Color.Transparent };
            try { pic.Image = Icon.ExtractAssociatedIcon(Application.ExecutablePath).ToBitmap(); } catch { }
            f.Controls.Add(pic);
            var t = Text(f, "LEONIDA", 104, 30, 200, 40, Display(24f), Acc); t.AutoSize = true;
            var t2 = Text(f, "STUDIO", 0, 30, 200, 40, Display(24f), Txt); t2.AutoSize = true;
            f.Load += (s, e) => { t2.Left = t.Right - 4; };
            Text(f, sub, 106, 70, 460, 22, new Font("Segoe UI", 9.5f), Dim);
        }
    }

    static class Sys
    {
        public static void Shortcut(string lnk, string target, string workDir, string desc) {
            Type t = Type.GetTypeFromProgID("WScript.Shell");
            object sh = Activator.CreateInstance(t);
            object s = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, sh, new object[] { lnk });
            Type st = s.GetType();
            st.InvokeMember("TargetPath", BindingFlags.SetProperty, null, s, new object[] { target });
            st.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, s, new object[] { workDir });
            st.InvokeMember("IconLocation", BindingFlags.SetProperty, null, s, new object[] { target + ",0" });
            st.InvokeMember("Description", BindingFlags.SetProperty, null, s, new object[] { desc });
            st.InvokeMember("Save", BindingFlags.InvokeMethod, null, s, null);
        }
        // stop Leonida Studio if it runs from this folder (its own Python and server only)
        public static int StopApp(string dir) {
            int n = 0;
            foreach (var name in new[] { "python", "pythonw", "Leonida Studio" }) {
                foreach (var p in Process.GetProcessesByName(name)) {
                    try {
                        string path = p.MainModule.FileName;
                        if (path.StartsWith(dir, StringComparison.OrdinalIgnoreCase)) { p.Kill(); p.WaitForExit(3000); n++; }
                    } catch { }
                }
            }
            return n;
        }
        public static bool GameRunning() { return Process.GetProcessesByName("vodka").Length > 0; }
        public static long DirSize(string d) {
            long s = 0; try { foreach (var f in new DirectoryInfo(d).GetFiles("*", SearchOption.AllDirectories)) s += f.Length; } catch { } return s;
        }
        public static string VodkaDir() {
            string d = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VODKA");
            try {
                string cfg = File.ReadAllText(Path.Combine(Info.DataDir, "config.json"));
                var m = Regex.Match(cfg, "\"vodka_dir\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
                if (m.Success) d = Regex.Unescape(m.Groups[1].Value);
            } catch { }
            return d;
        }
    }

#if !UNINSTALL
    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            // silent: Setup.exe /S [/D=folder] [/noshortcuts] [/noreg]
            if (Array.Exists(args, a => a.Equals("/S", StringComparison.OrdinalIgnoreCase))) {
                string d = Info.DefaultDir;
                foreach (var a in args) if (a.StartsWith("/D=", StringComparison.OrdinalIgnoreCase)) d = a.Substring(3).Trim('"');
                // /update: started by Leonida Studio itself; keeps the shortcuts as they are and reopens the app
                bool upd = Array.Exists(args, a => a.Equals("/update", StringComparison.OrdinalIgnoreCase));
                bool sc = !upd && !Array.Exists(args, a => a.Equals("/noshortcuts", StringComparison.OrdinalIgnoreCase));
                bool reg = !Array.Exists(args, a => a.Equals("/noreg", StringComparison.OrdinalIgnoreCase));
                try {
                    if (upd) Thread.Sleep(1500);   // let the app answer its window before it is closed
                    Install(d, sc, sc, reg, (p, m) => Console.WriteLine(p + "% " + m));
                    if (upd) Process.Start(new ProcessStartInfo(Path.Combine(d, Info.Name + ".exe")) { WorkingDirectory = d });
                    return 0;
                }
                catch (Exception ex) {
                    if (upd) MessageBox.Show("Leonida Studio could not update:\n\n" + ex.Message + "\n\nYou can download the new version from its GitHub page.", Info.Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return 1;
                }
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            string dir = Info.DefaultDir;
            var f = Ui.Window(Info.Name + " Setup", 620, 430);
            Ui.Header(f, "Setup · version " + Info.Version + " · for your Windows account, no admin needed");
            Ui.Text(f, "Design the prints on Jason's clothes in GTA VI single player, through VODKA — and see them in the game, live.", 36, 120, 550, 40, new Font("Segoe UI", 10f), Ui.Txt);
            Ui.Text(f, "INSTALL TO", 36, 172, 300, 18, new Font("Segoe UI", 8.5f, FontStyle.Bold), Ui.Dim);
            var path = Ui.Text(f, dir, 36, 192, 450, 22, new Font("Consolas", 9.5f), Ui.Txt);
            var change = Ui.Btn(f, "Change…", 494, 184, 90, false);
            var desk = Ui.Check(f, "Shortcut on the desktop", 36, 228, 300, true);
            var menu = Ui.Check(f, "Shortcut in the Start menu", 36, 254, 300, true);
            var run = Ui.Check(f, "Start Leonida Studio when done", 36, 280, 300, true);
            Ui.Text(f, "Fan-made, for single player. Not made or endorsed by Rockstar Games or Take-Two. No game files are included: Leonida Studio reads your own copy of the game. Open-source parts and their licences are listed in Settings › About.", 36, 314, 550, 50, new Font("Segoe UI", 8.5f), Ui.Dim);
            var bar = new ProgressBar { Left = 36, Top = 376, Width = 300, Height = 10, Visible = false, Style = ProgressBarStyle.Continuous };
            f.Controls.Add(bar);
            var status = Ui.Text(f, "", 36, 360, 320, 16, new Font("Segoe UI", 8.5f), Ui.Dim);
            var cancel = Ui.Btn(f, "Cancel", 372, 368, 100, false);
            var install = Ui.Btn(f, "Install", 484, 368, 100, true);
            f.AcceptButton = install;
            cancel.Click += (s, e) => f.Close();
            change.Click += (s, e) => {
                using (var d = new FolderBrowserDialog { Description = "Install Leonida Studio into…", SelectedPath = Path.GetDirectoryName(dir) }) {
                    if (d.ShowDialog(f) == DialogResult.OK) { dir = Path.Combine(d.SelectedPath, Info.Name); path.Text = dir; }
                }
            };
            bool done = false;
            install.Click += (s, e) => {
                if (done) { f.Close(); return; }
                install.Enabled = cancel.Enabled = change.Enabled = false; bar.Visible = true;
                var th = new Thread(() => {
                    try {
                        Install(dir, desk.Checked, menu.Checked, (pct, msg) => f.BeginInvoke((Action)(() => { bar.Value = Math.Max(0, Math.Min(100, pct)); status.Text = msg; })));
                        f.BeginInvoke((Action)(() => {
                            done = true; status.Text = "Installed."; bar.Value = 100; install.Text = "Finish"; install.Enabled = true;
                            if (run.Checked) { try { Process.Start(new ProcessStartInfo(Path.Combine(dir, Info.Name + ".exe")) { WorkingDirectory = dir }); } catch { } f.Close(); }
                        }));
                    } catch (Exception ex) {
                        f.BeginInvoke((Action)(() => { MessageBox.Show(f, "Setup could not finish:\n\n" + ex.Message, Info.Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
                            install.Enabled = cancel.Enabled = change.Enabled = true; }));
                    }
                });
                th.IsBackground = true; th.Start();
            };
            Application.Run(f);
            return 0;
        }

        static void Install(string dir, bool desk, bool menu, Action<int, string> progress) { Install(dir, desk, menu, true, progress); }

        static void Install(string dir, bool desk, bool menu, bool register, Action<int, string> progress)
        {
            progress(2, "Closing Leonida Studio if it is open…");
            Sys.StopApp(dir);
            // replace the program files; your designs and settings live in %LOCALAPPDATA%\Leonida Studio and are kept
            foreach (var sub in new[] { "app", "runtime" }) {
                string d = Path.Combine(dir, sub);
                if (Directory.Exists(d)) { progress(4, "Removing the old version…"); Directory.Delete(d, true); }
            }
            Directory.CreateDirectory(dir);
            using (var res = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
            using (var zip = new ZipArchive(res, ZipArchiveMode.Read)) {
                int i = 0, n = zip.Entries.Count;
                foreach (var e in zip.Entries) {
                    string dest = Path.GetFullPath(Path.Combine(dir, e.FullName));
                    if (!dest.StartsWith(Path.GetFullPath(dir), StringComparison.OrdinalIgnoreCase)) continue;
                    if (e.FullName.EndsWith("/")) { Directory.CreateDirectory(dest); }
                    else { Directory.CreateDirectory(Path.GetDirectoryName(dest)); e.ExtractToFile(dest, true); }
                    if (++i % 40 == 0) progress(5 + 85 * i / n, "Copying files… " + i + " of " + n);
                }
            }
            File.WriteAllText(Path.Combine(dir, "app", "installed.txt"), Info.Version);
            progress(92, "Creating shortcuts…");
            string exe = Path.Combine(dir, Info.Name + ".exe");
            if (desk) Sys.Shortcut(Info.Desktop, exe, dir, "Design the prints on Jason's clothes");
            if (menu) Sys.Shortcut(Info.StartMenu, exe, dir, "Design the prints on Jason's clothes");
            if (register)
            using (var k = Registry.CurrentUser.CreateSubKey(Info.Key)) {
                k.SetValue("DisplayName", Info.Name);
                k.SetValue("DisplayVersion", Info.Version);
                k.SetValue("Publisher", "Leonida Studio (fan-made)");
                k.SetValue("DisplayIcon", exe + ",0");
                k.SetValue("InstallLocation", dir);
                k.SetValue("UninstallString", "\"" + Path.Combine(dir, "Uninstall " + Info.Name + ".exe") + "\"");
                k.SetValue("NoModify", 1, RegistryValueKind.DWord);
                k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                k.SetValue("EstimatedSize", (int)(Sys.DirSize(dir) / 1024), RegistryValueKind.DWord);
            }
            progress(100, "Done");
        }
    }
#else
    static class Program
    {
        [STAThread]
        static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            string dir = Path.GetDirectoryName(Application.ExecutablePath);
            string vodka = Sys.VodkaDir();
            var f = Ui.Window("Uninstall " + Info.Name, 600, 380);
            Ui.Header(f, "Uninstall · version " + Info.Version);
            Ui.Text(f, "Leonida Studio will be removed from this PC. Choose what else to undo:", 36, 118, 540, 22, new Font("Segoe UI", 10f), Ui.Txt);
            var plug = Ui.Check(f, "Give VODKA its own texture plugin back and remove Leonida Studio's plugins", 36, 150, 540, true);
            var mods = Ui.Check(f, "Remove your prints from the game (VODKA › mods › textures › leonida-studio)", 36, 176, 540, true);
            var data = Ui.Check(f, "Also delete your designs, settings and catalogue", 36, 202, 540, false);
            Ui.Text(f, "Your designs are in " + Info.DataDir + ". Keep them to use them again after reinstalling.", 56, 226, 520, 34, new Font("Segoe UI", 8.5f), Ui.Dim);
            var status = Ui.Text(f, "", 36, 330, 300, 18, new Font("Segoe UI", 8.5f), Ui.Dim);
            var cancel = Ui.Btn(f, "Cancel", 352, 320, 100, false);
            var go = Ui.Btn(f, "Uninstall", 464, 320, 100, true);
            cancel.Click += (s, e) => f.Close();
            go.Click += (s, e) => {
                if ((plug.Checked || mods.Checked) && Sys.GameRunning()) {
                    MessageBox.Show(f, "Close the game first: VODKA keeps its plugins and textures open while it runs.", Info.Name, MessageBoxButtons.OK, MessageBoxIcon.Information); return;
                }
                go.Enabled = cancel.Enabled = false; status.Text = "Removing…";
                try {
                    Sys.StopApp(dir);
                    string note = "";
                    if (plug.Checked) {
                        string bk = Path.Combine(Info.DataDir, "backups", "vodka", "vise-textures.asi");
                        string dest = Path.Combine(vodka, "plugins", "vise-textures.asi");
                        if (File.Exists(bk)) File.Copy(bk, dest, true);
                        else note = "\n\nVODKA's original texture plugin was not backed up here; reinstall VISE from VODKA if you want it back.";
                        foreach (var rel in new[] { @"plugins\leonida-wardrobe.asi", @"scripts\leonida_studio_refresh.luau" }) { try { File.Delete(Path.Combine(vodka, rel)); } catch { } }
                        try { Directory.Delete(Path.Combine(vodka, "mods", "leonida"), true); } catch { }
                    }
                    if (mods.Checked) { try { Directory.Delete(Path.Combine(vodka, "mods", "textures", "leonida-studio"), true); } catch { } }
                    if (data.Checked) {
                        if (!plug.Checked) { // keep the backup of VODKA's plugin, it may still be needed
                            foreach (var d in Directory.GetDirectories(Info.DataDir)) if (!d.EndsWith("backups")) try { Directory.Delete(d, true); } catch { }
                            foreach (var x in Directory.GetFiles(Info.DataDir)) try { File.Delete(x); } catch { }
                        } else { try { Directory.Delete(Info.DataDir, true); } catch { } }
                    }
                    foreach (var l in new[] { Info.Desktop, Info.StartMenu }) try { File.Delete(l); } catch { }
                    Registry.CurrentUser.DeleteSubKeyTree(Info.Key, false);
                    // the program folder goes once this window has closed
                    Process.Start(new ProcessStartInfo("cmd.exe", "/c timeout /t 2 /nobreak >nul & rmdir /s /q \"" + dir + "\"") { CreateNoWindow = true, UseShellExecute = false, WorkingDirectory = Path.GetTempPath() });
                    MessageBox.Show(f, "Leonida Studio was removed." + note, Info.Name, MessageBoxButtons.OK, MessageBoxIcon.Information);
                    f.Close();
                } catch (Exception ex) {
                    MessageBox.Show(f, "Could not finish:\n\n" + ex.Message, Info.Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
                    go.Enabled = cancel.Enabled = true;
                }
            };
            Application.Run(f);
        }
    }
#endif
}
