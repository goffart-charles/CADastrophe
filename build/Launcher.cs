using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Windows.Forms;

internal static class Launcher {
    private const int InstallExitCode = 42;
    private static readonly Regex InstallerName = new Regex(
        @"\ACADastrophe-[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}-windows-x64-setup\.exe\z");

    // Windows CommandLineToArgvW quoting, including quotes and trailing slashes.
    private static string Quote(string value) {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in value) {
            if (c == '\\') { slashes++; continue; }
            result.Append('\\', c == '"' ? slashes * 2 + 1 : slashes);
            result.Append(c);
            slashes = 0;
        }
        result.Append('\\', slashes * 2);
        return result.Append('"').ToString();
    }

    private static string PowerShellLiteral(string value) {
        return "'" + value.Replace("'", "''") + "'";
    }

    private static bool IsLink(string path) {
        return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0;
    }

    private static void PruneUpdateFiles(string cache) {
        // Remove only recognised leftovers after a crash or power loss. Live
        // downloads and the currently running installer do their own cleanup.
        try {
            if (!Directory.Exists(cache) || IsLink(cache)) return;
            foreach (string folder in Directory.GetDirectories(cache)) {
                var match = Regex.Match(Path.GetFileName(folder), @"\A([0-9]+)-[0-9a-f]{32}\z");
                int owner;
                if (!match.Success || !int.TryParse(match.Groups[1].Value, out owner) || IsLink(folder) ||
                    Directory.GetLastWriteTimeUtc(folder) > DateTime.UtcNow.AddDays(-7)) continue;
                try {
                    using (Process.GetProcessById(owner)) { continue; }
                } catch (ArgumentException) { }
                foreach (string file in Directory.GetFiles(folder)) {
                    string name = Path.GetFileName(file);
                    if ((name == "install.txt" || name == "setup.part" || InstallerName.IsMatch(name)) &&
                        !IsLink(file)) File.Delete(file);
                }
                if (Directory.GetFileSystemEntries(folder).Length == 0) Directory.Delete(folder);
            }
        } catch (IOException) { } catch (UnauthorizedAccessException) { }
    }

    private static void StartUpdate(string root, string directory, int launcherId) {
        string ticket = Path.Combine(directory, "install.txt");
        if (!File.Exists(ticket) || IsLink(directory) || IsLink(ticket) || new FileInfo(ticket).Length > 256)
            throw new InvalidOperationException("Demande de mise à jour introuvable ou invalide.");
        string[] request = File.ReadAllLines(ticket, Encoding.ASCII);
        if (request.Length != 2 || !InstallerName.IsMatch(request[0]) ||
            !Regex.IsMatch(request[1], @"\A[0-9a-f]{64}\z"))
            throw new InvalidOperationException("Demande de mise à jour invalide.");
        string installer = Path.Combine(directory, request[0]);
        if (!File.Exists(installer) || IsLink(installer))
            throw new InvalidOperationException("Installeur introuvable.");
        File.Delete(ticket);
        string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        if (String.IsNullOrEmpty(local)) local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string log = Path.Combine(local,
            "CADastrophe", "logs", "update.log");
        // The helper has no files in the installation directory. Wait until
        // the launcher and Python are both gone, then own the temporary file
        // until Setup exits. -EncodedCommand avoids cmd.exe path interpolation.
        string script = "$ErrorActionPreference = 'Stop'\n" +
            "$exe = " + PowerShellLiteral(installer) + "\n" +
            "$folder = " + PowerShellLiteral(directory) + "\n" +
            "$log = " + PowerShellLiteral(log) + "\n" +
            "try {\n" +
            "  $launcher = Get-Process -Id " + launcherId + " -ErrorAction SilentlyContinue\n" +
            "  if ($launcher) { $launcher.WaitForExit() }\n" +
            "  if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ne " + PowerShellLiteral(request[1]) +
            ") { throw 'Empreinte de l''installeur invalide.' }\n" +
            "  $setup = Start-Process -FilePath $exe -WorkingDirectory $folder -ArgumentList @(" +
            PowerShellLiteral("/DIR=\"" + Path.GetDirectoryName(Path.Combine(root, "CADastrophe.exe")) + "\"") +
            ", '/NOCLOSEAPPLICATIONS', '/NORESTARTAPPLICATIONS') -PassThru\n" +
            "  $setup.WaitForExit()\n" +
            "  if ($setup.ExitCode -ne 0) {\n" +
            "    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($log))\n" +
            "    Add-Content -LiteralPath $log -Value ('Sortie de l''installeur : ' + $setup.ExitCode)\n" +
            "  }\n" +
            "} catch {\n" +
            "  [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($log))\n" +
            "  Add-Content -LiteralPath $log -Value $_.Exception.Message\n" +
            "  Add-Type -AssemblyName System.Windows.Forms\n" +
            "  [void][System.Windows.Forms.MessageBox]::Show('Mise à jour impossible. Détails : ' + $log, 'CADastrophe')\n" +
            "} finally {\n" +
            "  Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue\n" +
            "  try { [IO.Directory]::Delete($folder, $false) } catch { }\n" +
            "}\n";
        string powershell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
        var helper = new ProcessStartInfo(powershell, "-NoProfile -NonInteractive -EncodedCommand " +
            Convert.ToBase64String(Encoding.Unicode.GetBytes(script)));
        helper.WorkingDirectory = Environment.SystemDirectory;
        helper.UseShellExecute = false;
        helper.CreateNoWindow = true;
        try {
            using (var process = Process.Start(helper)) {
                if (process == null) throw new InvalidOperationException("Assistant de mise à jour introuvable.");
            }
        } catch {
            try { File.Delete(installer); Directory.Delete(directory); }
            catch (IOException) { } catch (UnauthorizedAccessException) { }
            throw;
        }
    }

    [STAThread]
    private static int Main(string[] args) {
        try {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string runtime = Path.Combine(root, "runtime");
            int launcherId = Process.GetCurrentProcess().Id;
            string cache = Path.Combine(Path.GetTempPath(), "CADastrophe-updates");
            PruneUpdateFiles(cache);
            string handoff = Path.Combine(cache, launcherId + "-" + Guid.NewGuid().ToString("N"));
            var arguments = new StringBuilder("-I -B " + Quote(Path.Combine(root, "bootstrap.py")));
            foreach (string arg in args) arguments.Append(" " + Quote(arg));
            var info = new ProcessStartInfo(Path.Combine(runtime, "pythonw.exe"), arguments.ToString());
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.EnvironmentVariables.Remove("PYTHONHOME");
            info.EnvironmentVariables.Remove("PYTHONPATH");
            info.EnvironmentVariables.Remove("CADASTROPHE_UPDATE_HANDOFF");
            info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            if (!Directory.Exists(cache) || !IsLink(cache))
                info.EnvironmentVariables["CADASTROPHE_UPDATE_HANDOFF"] = handoff;
            info.EnvironmentVariables["PATH"] = runtime + ";" + Path.Combine(runtime, "Library", "bin") + ";" + Path.Combine(runtime, "Scripts") + ";" + Environment.GetEnvironmentVariable("PATH");
            using (var process = Process.Start(info)) {
                process.WaitForExit();
                if (process.ExitCode != InstallExitCode) return process.ExitCode;
            }
            StartUpdate(root, handoff, launcherId);
            return 0;
        } catch (Exception error) {
            MessageBox.Show(error.Message, "Démarrage de CADastrophe", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
