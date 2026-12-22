// "Leonida Studio.exe": starts the app with its bundled Python (no console window).
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Leonida Studio")]
[assembly: AssemblyProduct("Leonida Studio")]
[assembly: AssemblyVersion("1.0.0.0")]

static class LeonidaLauncher
{
    [STAThread]
    static void Main()
    {
        string dir = Path.GetDirectoryName(Application.ExecutablePath);
        string py = Path.Combine(dir, "runtime", "pythonw.exe");
        string app = Path.Combine(dir, "app");
        if (!File.Exists(py) || !File.Exists(Path.Combine(app, "launcher.pyw")))
        {
            MessageBox.Show("Leonida Studio's files are incomplete. Please run the installer again.", "Leonida Studio", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        Process.Start(new ProcessStartInfo(py, "\"" + Path.Combine(app, "launcher.pyw") + "\"") { WorkingDirectory = app, UseShellExecute = false });
    }
}
