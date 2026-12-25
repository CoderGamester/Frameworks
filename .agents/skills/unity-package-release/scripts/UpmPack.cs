using System;
using System.IO;
using System.Threading;
using UnityEditor;
using UnityEditor.PackageManager;
using UnityEditor.PackageManager.Requests;

/// <summary>Packs a local UPM package in a cached Editor project with its own Unity lock.</summary>
public static class UpmPack
{
    /// <summary>Writes the pack result to the requested file and exits the Editor.</summary>
    public static void Run()
    {
        string resultFile = null;

        try
        {
            var packageFolder = Path.GetFullPath(RequireArg("-packageFolder"));
            var outDir = Path.GetFullPath(RequireArg("-outDir"));
            resultFile = RequireArg("-resultFile");

            var timeoutSeconds = 300;
            var rawTimeout = GetArg("-timeoutSeconds");
            if (!string.IsNullOrEmpty(rawTimeout))
            {
                int.TryParse(rawTimeout, out timeoutSeconds);
            }

            if (!File.Exists(Path.Combine(packageFolder, "package.json")))
            {
                throw new FileNotFoundException($"no package.json under '{packageFolder}'");
            }

            Directory.CreateDirectory(outDir);

            // The two-argument overload keeps signed-in organization metadata out of the archive.
            var request = Client.Pack(packageFolder, outDir);

            // UPM runs in a child process, so batch mode can poll without an Editor update callback.
            var deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
            while (!request.IsCompleted)
            {
                if (DateTime.UtcNow > deadline)
                {
                    throw new TimeoutException(
                        $"Client.Pack still {request.Status} after {timeoutSeconds}s");
                }

                Thread.Sleep(100);
            }

            if (request.Status != StatusCode.Success)
            {
                var error = request.Error;
                throw new Exception(
                    $"Client.Pack failed: {error?.errorCode} :: {error?.message}");
            }

            var tarball = request.Result != null ? request.Result.tarballPath : null;
            if (string.IsNullOrEmpty(tarball) || !File.Exists(tarball))
            {
                throw new FileNotFoundException(
                    $"Pack reported Success but no file exists at '{tarball}'");
            }

            // Keep the result separate from stdout, where Editor log messages can interleave.
            File.WriteAllText(resultFile, "OK\n" + tarball + "\n");
            EditorApplication.Exit(0);
        }
        catch (Exception e)
        {
            try
            {
                if (resultFile != null)
                {
                    File.WriteAllText(resultFile, "FAIL\n" + e.GetType().Name + ": " + e.Message + "\n");
                }
            }
            catch
            {
                // The exit code reports failure if the result file cannot be written.
            }

            Console.Error.WriteLine("UPMPACK_FAIL " + e);
            EditorApplication.Exit(20);
        }
    }

    private static string GetArg(string name)
    {
        var args = Environment.GetCommandLineArgs();
        for (var i = 0; i < args.Length - 1; i++)
        {
            if (args[i] == name)
            {
                return args[i + 1];
            }
        }

        return null;
    }

    private static string RequireArg(string name)
    {
        var value = GetArg(name);
        if (string.IsNullOrEmpty(value))
        {
            throw new ArgumentException($"missing required argument {name}");
        }

        return value;
    }
}
