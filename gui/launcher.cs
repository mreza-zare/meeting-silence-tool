using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        string exeDir = AppDomain.CurrentDomain.BaseDirectory;
        string script = Path.Combine(exeDir, @"gui\app.py");
        if (!File.Exists(script))
        {
            ShowError("Application file not found:\n" + script);
            return 1;
        }

        string python = FindPython();
        if (python == null)
        {
            ShowError("Python was not found.\nThis app requires Python with PyQt5 installed.");
            return 1;
        }

        string arguments = "-u \"" + script + "\"";
        foreach (string arg in args)
        {
            arguments += " \"" + arg.Replace("\"", "\\\"") + "\"";
        }

        try
        {
            var info = new ProcessStartInfo();
            info.FileName = python;
            info.Arguments = arguments;
            info.WorkingDirectory = exeDir;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.EnvironmentVariables["PYTHONUTF8"] = "1";
            info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            Process.Start(info);
            return 0;
        }
        catch (Exception ex)
        {
            ShowError("Failed to launch the application:\n" + ex.Message);
            return 1;
        }
    }

    private static string FindPython()
    {
        string env = Environment.GetEnvironmentVariable("MEETING_SILENCE_PYTHONW");
        if (!string.IsNullOrEmpty(env) && File.Exists(env))
        {
            return env;
        }

        string[] fixedPaths = new string[]
        {
            @"D:\Python\pythonw.exe",
            @"C:\Python314\pythonw.exe",
            @"C:\Python313\pythonw.exe",
            @"C:\Python312\pythonw.exe",
            @"C:\Python311\pythonw.exe",
            @"C:\Python310\pythonw.exe"
        };
        foreach (string path in fixedPaths)
        {
            if (File.Exists(path))
            {
                return path;
            }
        }

        string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string dir in pathEnv.Split(';'))
        {
            string clean = dir.Trim().Trim('"');
            if (clean.Length == 0)
            {
                continue;
            }
            try
            {
                string candidate = Path.Combine(clean, "pythonw.exe");
                if (File.Exists(candidate))
                {
                    return candidate;
                }
            }
            catch
            {
            }
        }

        foreach (string dir in pathEnv.Split(';'))
        {
            string clean = dir.Trim().Trim('"');
            if (clean.Length == 0)
            {
                continue;
            }
            try
            {
                string candidate = Path.Combine(clean, "python.exe");
                if (File.Exists(candidate))
                {
                    return candidate;
                }
            }
            catch
            {
            }
        }
        return null;
    }

    private static void ShowError(string message)
    {
        MessageBox.Show(message, "Meeting Silence Tool",
            MessageBoxButtons.OK, MessageBoxIcon.Error);
    }
}
