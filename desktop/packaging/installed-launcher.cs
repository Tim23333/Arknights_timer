using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("微风的工具包")]
[assembly: AssemblyProduct("微风的工具包")]
[assembly: AssemblyFileVersion(InstalledVersion.Value)]

internal static class InstalledLauncher
{
    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string root = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory).FullName.TrimEnd(Path.DirectorySeparatorChar);
            string app = Path.Combine(root, "app");
            var start = new ProcessStartInfo(Path.Combine(app, "微风的工具包.exe"))
            {
                UseShellExecute = false,
                WorkingDirectory = app,
                Arguments = string.Join(" ", args.Select(LauncherArguments.Quote)),
            };
            start.EnvironmentVariables["BREEZE_INSTALL_ROOT"] = root;
            start.EnvironmentVariables["BREEZE_PORTABLE_ROOT"] = root;
            using (Process.Start(start)) { }
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "微风的工具包无法启动", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
