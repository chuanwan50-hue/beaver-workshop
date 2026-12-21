using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32;

namespace Beaver;

// Discovery only. Never start the app or read its profile.
internal static class WorkBuddy
{
    private static string? VersionOf(string path)
    {
        try
        {
            if (!Path.IsPathFullyQualified(path) || path.StartsWith(@"\\") ||
                !Path.GetFileName(path).Equals("WorkBuddy.exe",StringComparison.OrdinalIgnoreCase)) return null;
            var drive=new DriveInfo(Path.GetPathRoot(path)!);
            if (!drive.IsReady || drive.DriveType!=DriveType.Fixed) return null;
            FileInfo file=new(path);
            if (!file.Exists || file.Length<4096 || file.LinkTarget is not null) return null;
            using (var reader=new BinaryReader(file.OpenRead())) {
                if (reader.ReadUInt16()!=0x5a4d) return null;
                reader.BaseStream.Position=0x3c;
                int offset=reader.ReadInt32();
                if (offset<64 || offset+4L>file.Length) return null;
                reader.BaseStream.Position=offset;
                if (reader.ReadUInt32()!=0x4550) return null;
            }
            var info=FileVersionInfo.GetVersionInfo(file.FullName);
            if (!string.Equals(info.ProductName?.Trim(),"WorkBuddy",StringComparison.OrdinalIgnoreCase)) return null;
            return Version.TryParse(info.ProductVersion,out var v)?v.ToString(): "unknown";
        } catch { return null; }
    }

    internal static string Detect()
    {
        var paths=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach(var folder in new[]{Environment.SpecialFolder.DesktopDirectory,Environment.SpecialFolder.CommonDesktopDirectory,
                                     Environment.SpecialFolder.Programs,Environment.SpecialFolder.CommonPrograms})
        {
            string parent=Environment.GetFolderPath(folder);
            if (!Path.IsPathFullyQualified(parent) || parent.StartsWith(@"\\")) continue;
            foreach (string file in new[]{"WorkBuddy.lnk", @"WorkBuddy\WorkBuddy.lnk"})
            {
                string link=Path.Combine(parent,file);
                if (!File.Exists(link))continue;
                try {
                    Type? type=Type.GetTypeFromProgID("WScript.Shell");
                    if (type is null)continue;
                    dynamic shell=Activator.CreateInstance(type)!;
                    dynamic info=shell.CreateShortcut(link);
                    try { paths.Add((string)info.TargetPath); }
                    finally { Marshal.FinalReleaseComObject(info); Marshal.FinalReleaseComObject(shell); }
                } catch { }
            }
        }
        foreach (string hive in new[]{"HKEY_CURRENT_USER","HKEY_LOCAL_MACHINE"})
        {
            try {
                if (Registry.GetValue(hive+@"\Software\Microsoft\Windows\CurrentVersion\App Paths\WorkBuddy.exe","",null) is string file)
                    paths.Add(file.Trim('"'));
            } catch { }
        }
        foreach (var location in new[]{Environment.SpecialFolder.LocalApplicationData,Environment.SpecialFolder.ProgramFiles})
        {
            string folder=Environment.GetFolderPath(location);
            paths.Add(Path.Combine(folder,"WorkBuddy","WorkBuddy.exe"));
            paths.Add(Path.Combine(folder,"Programs","WorkBuddy","WorkBuddy.exe"));
        }
        string result="";
        foreach(string path in paths) {
            string? ver=VersionOf(path);
            if (ver is null)continue;
            if (result!="") return "ambiguous";
            result=ver;
        }
        return result;
    }
}
