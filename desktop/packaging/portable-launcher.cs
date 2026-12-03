using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("微风的工具包")]
[assembly: AssemblyProduct("微风的工具包")]
[assembly: AssemblyFileVersion(Payload.Version + ".0")]
[assembly: AssemblyInformationalVersion(Payload.Version)]

internal static class PortableLauncher
{
    private const string Product = "微风的工具包";
    private const string ApplicationFile = Product + ".exe";

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string portableRoot = AppDomain.CurrentDomain.BaseDirectory;
            string cache = Path.Combine(portableRoot, "data", "runtime");
            string runtime = Path.Combine(cache, Payload.Sha256);
            ExtractOnce(cache, runtime);

            var start = new ProcessStartInfo(Path.Combine(runtime, ApplicationFile))
            {
                UseShellExecute = false,
                WorkingDirectory = runtime,
                Arguments = string.Join(" ", args.Select(QuoteArgument)),
            };
            start.EnvironmentVariables["BREEZE_PORTABLE_ROOT"] = portableRoot;
            using (var app = Process.Start(start))
                return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, Product + "无法启动", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static void ExtractOnce(string cache, string runtime)
    {
        string user = WindowsIdentity.GetCurrent().User.Value;
        using (var mutex = new Mutex(false, @"Global\BreezeToolkit." + user + "." + Payload.Sha256))
        {
            try { mutex.WaitOne(); }
            catch (AbandonedMutexException) { /* The staging folder was never published. */ }
            try
            {
                if (File.Exists(Path.Combine(runtime, ApplicationFile))) return;
                Directory.CreateDirectory(cache);
                string stage = Path.Combine(cache, ".extract-" + Guid.NewGuid().ToString("N"));
                try
                {
                    using (var archive = Assembly.GetExecutingAssembly().GetManifestResourceStream("Breeze.Payload"))
                    using (var sha = SHA256.Create())
                    {
                        string actual = BitConverter.ToString(sha.ComputeHash(archive)).Replace("-", "");
                        if (!actual.Equals(Payload.Sha256, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("程序内置文件校验失败，请重新获取完整 EXE。");
                        archive.Position = 0;
                        using (var zip = new ZipArchive(archive, ZipArchiveMode.Read))
                            zip.ExtractToDirectory(stage);
                    }
                    Directory.Move(stage, runtime);
                }
                finally
                {
                    if (Directory.Exists(stage)) Directory.Delete(stage, true);
                }
            }
            finally { mutex.ReleaseMutex(); }
        }
    }

    // A run of backslashes before a quote or the closing quote must be escaped.
    private static string QuoteArgument(string argument)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in argument)
        {
            if (character == '\\') { slashes++; continue; }
            result.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
            result.Append(character);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }
}
