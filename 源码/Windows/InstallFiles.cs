using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.Json;
using Microsoft.Win32.SafeHandles;

namespace Beaver;

internal static partial class Install
{
    internal const string Name = "河狸工坊";
    internal const string Setup = "安装河狸工坊.exe";
    internal const string Exe = "BeaverWorkshop.exe";
    private const string ListFile = "package-files.json";
    private const string Dll = "BeaverWorkshop.dll";
    private const string Deps = "BeaverWorkshop.deps.json";
    private const string Series = "0.1.";
    private const int Build = 18;
    private sealed record Entry(string Location, string Package, string[] Links, bool Launch, bool Removed, string Portable="");
    private sealed record Package(int Revision, string Digest, Dictionary<string,string> Files, bool Missing=false);
    private static bool Same(string a,string b) => string.Equals(a,b,StringComparison.OrdinalIgnoreCase);
    private static void Check(bool ok,string error) { if (!ok) throw new IOException(error); }

    // File.Exists silently reports access errors as "missing". Only accept actual absence.
    private static FileAttributes? Attributes(string path)
    {
        try {
            var a=File.GetAttributes(path);
            Check(!a.HasFlag(FileAttributes.ReparsePoint),"路径含链接或重定向，已停止变更。\n"+path);
            return a;
        } catch (FileNotFoundException) { return null; }
          catch (DirectoryNotFoundException) { return null; }
    }

    private static bool Present(string file)
    {
        var a=Attributes(file);
        Check(a is null || !a.Value.HasFlag(FileAttributes.Directory),"文件位置异常，请核对。\n"+file);
        return a!=null;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct StandardInfo { public long Allocation,Length; public uint Links; public byte Deleting,Directory; }
    [DllImport("kernel32.dll",SetLastError=true)]
    private static extern bool GetFileInformationByHandleEx(SafeFileHandle file,int kind,out StandardInfo info,uint size);

    private static FileStream ReadFile(string path)
    {
        Check(Present(path),"缺少文件，请核对原位置。\n"+path);
        var file=File.OpenRead(path);
        if (OperatingSystem.IsWindows() && (!GetFileInformationByHandleEx(file.SafeFileHandle,1,out var info,
                (uint)Marshal.SizeOf<StandardInfo>()) || info.Links!=1)) {
            file.Dispose();
            throw new IOException("无法确认文件唯一，已保留原件。\n"+path);
        }
        return file;
    }
    private static string Hash(string path)
    {
        using var input=ReadFile(path);
        return Convert.ToHexString(SHA256.HashData(input));
    }
    private static JsonDocumentOptions JsonOptions=>new(){AllowDuplicateProperties=false};
    private static JsonDocument Document(string path)
    {
        using var file=ReadFile(path);
        return JsonDocument.Parse(file,JsonOptions);
    }
    private static bool Digest(string? s) => s is {Length:64} && s.All(char.IsAsciiHexDigit);
    private static bool ValidPart(string v) => v.Length>0 && v[^1]!='.' && v[^1]!=' ' &&
        v.IndexOfAny(Path.GetInvalidFileNameChars())<0 && !v.Contains(':') && !v.Contains('\\');

    private static int Revision(string version)
    {
        if (!version.StartsWith(Series,StringComparison.Ordinal) ||
            !int.TryParse(version.AsSpan(Series.Length),out int revision) || version!=Series+revision || revision<9 || (revision<Build && revision is not (9 or 17)))
            throw new IOException("此版本或通道不兼容，原程序和资料已保留。\n"+version);
        Check(revision<=Build,"已安装更高版本 "+version+"，不支持降级。");
        return revision;
    }

    private static string VersionAt(string root)
    {
        if(!Present(Path.Combine(root,Deps))) {
            string program=Path.Combine(root,Present(Path.Combine(root,Dll))?Dll:Exe);
            using var file=ReadFile(program);
            var info=FileVersionInfo.GetVersionInfo(program);
            Check(info.ProductName==Name && !string.IsNullOrEmpty(info.ProductVersion),"缺少同产品的版本证据。");
            return info.ProductVersion!;
        }
        using var json=Document(Path.Combine(root,Deps));
        var keys=json.RootElement.GetProperty("libraries").EnumerateObject()
            .Where(x=>x.Name.StartsWith("BeaverWorkshop/",StringComparison.Ordinal)).ToArray();
        Check(keys.Length==1 && keys[0].Value.GetProperty("type").GetString()=="project",
              "无法确认河狸工坊版本或通道。");
        return keys[0].Name["BeaverWorkshop/".Length..];
    }

    // Never follow a directory junction, even to read one of the listed components.
    private static void CheckTree(string root,Dictionary<string,string> map)
    {
        var dirs=new HashSet<string>(StringComparer.Ordinal);
        foreach (string key in map.Keys)
            for(int n=key.IndexOf('/');n>=0;n=key.IndexOf('/',n+1)) dirs.Add(key[..n]);
        void Visit(string dir)
        {
            foreach(string child in Directory.EnumerateFileSystemEntries(dir))
            {
                string rel=Path.GetRelativePath(root,child).Replace('\\','/');
                var a=Attributes(child) ?? throw new IOException("检查中目录已变，请重试。");
                if(a.HasFlag(FileAttributes.Directory)) {
                    Check(dirs.Contains(rel),"程序目录含额外目录，保留原位置。\n"+child);
                    Visit(child);
                } else Check(rel==ListFile || map.ContainsKey(rel),"程序目录含其他文件，保留原位置。\n"+child);
            }
        }
        Visit(root);
    }

    // The only incomplete tree eligible for explicit repair is an exact, registered
    // copy of this build. No changed file, changed list or extra item is accepted.
    private static Package Verify(string root,string? expected=null,bool repairMissing=false)
    {
        Check(Attributes(root)?.HasFlag(FileAttributes.Directory)==true,"程序目录离线或缺失，请核对。\n"+root);
        string list=Path.Combine(root,ListFile);
        string hash=Hash(list);
        if(expected!=null) Check(Same(hash,expected),"清单与登记不符，原件已保留。\n"+root);
        using var json=Document(list);
        var map=new Dictionary<string,string>(StringComparer.Ordinal);
        var unique=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach(var item in json.RootElement.EnumerateObject())
        {
            string key=item.Name;
            string? value=item.Value.GetString();
            Check(unique.Add(key) && !Same(key,ListFile) && key.Split('/').All(ValidPart) && Digest(value),
                  "安装清单中有重复或异常路径。");
            map.Add(key,value!);
        }
        CheckTree(root,map);
        int revision=Revision(VersionAt(root));
        Check(revision==Build,"旧解压版只保留原程序和资料，不作为新版安装源。");
        string[] basic={Exe,Setup,Dll,Deps,"core/beaver_assignment.py","core/trusted_install.py",
            "core/managed_request.py","core/panel.py","panel.html","bot-quick.html","runtime/python.exe"};
        Check(basic.All(map.ContainsKey) && map.ContainsKey("core/stable_adoption.py") && Same(map[Exe],map[Setup]),
              "缺少安装清单或核心组件。");
        bool missing=false;
        foreach(var (key,digest) in map)
        {
            string file=Path.GetFullPath(Path.Combine(root,key));
            Check(file.StartsWith(root+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase),
                  "清单路径超出程序目录。");
            if(repairMissing && expected!=null && revision==Build && !Present(file)) { missing=true; continue; }
            Check(Same(Hash(file),digest),"组件已改变，未覆盖原件。\n"+file);
        }
        if(Present(Path.Combine(root,Dll))) {
            var actual=FileVersionInfo.GetVersionInfo(Path.Combine(root,Dll));
            Check(actual.ProductName==Name && actual.ProductVersion==Series+revision,
                  "程序身份或实际版本与清单不一致。");
        }
        Check(Same(Hash(list),hash),"检查期间清单已变。");
        return new Package(revision,hash,map,missing);
    }

    // Only discard files from our own failed staging operation. A changed or
    // unlisted item keeps the guard in place for manual inspection.
    private static void DiscardStaging(string staged,Package source)
    {
        Check(Attributes(staged)?.HasFlag(FileAttributes.Directory)==true,"暂存位置已变化。");
        CheckTree(staged,source.Files);
        void Visit(string dir)
        {
            foreach(string child in Directory.EnumerateFileSystemEntries(dir)) {
                if(Attributes(child)?.HasFlag(FileAttributes.Directory)==true) Visit(child);
                else {
                    string key=Path.GetRelativePath(staged,child).Replace('\\','/');
                    Check(Same(Hash(child),key==ListFile?source.Digest:source.Files[key]),"暂存文件有变化，保留现场。");
                    File.Delete(child);
                }
            }
            Directory.Delete(dir);
        }
        Visit(staged);
    }

    private static void SaveNew(string path,object value)
    {
        using var stream=new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.None);
        JsonSerializer.Serialize(stream,value);
        stream.Flush(true);
    }

    // Only reverse moves actually completed by this operation. Never replace a file
    // added by someone else during rollback. Keep the guard if any reversal fails.
    private sealed class Switch
    {
        private readonly Stack<Action> undo=new();
        internal void MoveDir(string from,string to)
        {
            Directory.Move(from,to);
            undo.Push(()=>Directory.Move(to,from));
        }
        internal void MoveFile(string from,string to,string digest,string? rollbackPath=null)
        {
            Check(Same(Hash(from),digest),"文件已变化，停止切换。\n"+from);
            File.Move(from,to);
            undo.Push(()=>{
                Check(Same(Hash(to),digest),"文件已变化，请核对备份。\n"+to);
                File.Move(to,rollbackPath??from);
            });
        }
        internal void Record(string path,string? previous,string id,Entry next)
        {
            string temp=path+"."+id+".new";
            SaveNew(temp,next);
            string hash=Hash(temp);
            Check(File.ReadAllText(temp)==JsonSerializer.Serialize(next),"安装登记写入失败。");
            if(previous!=null) MoveFile(path,path+"."+id+".bak",previous);
            MoveFile(temp,path,hash);
        }
        internal void Rollback()
        {
            var errors=new List<string>();
            while(undo.TryPop(out var action))
                try { action(); } catch(Exception e) { errors.Add(e.Message); }
            Check(errors.Count==0,"未能完全回退，请保留现场并核对。\n"+string.Join("\n",errors));
        }
    }

    private static Entry ReadEntry(JsonElement json)
    {
        Check(json.EnumerateObject().All(p=>p.Name is "Location" or "Package" or "Links" or "Launch" or "Removed" or "Portable"),
              "登记格式或程序通道无法核准，保留原件。");
        var e=json.Deserialize<Entry>();
        if(e is null || string.IsNullOrWhiteSpace(e.Location) || !Digest(e.Package) || e.Links is not {Length:2}
            || e.Links.Any(s=>s!="" && !Digest(s)) || !json.TryGetProperty("Launch",out _) ||
            !json.TryGetProperty("Removed",out _) || e.Portable is null)
            throw new IOException("原安装登记不完整，请先找回原记录。");
        return e;
    }

    private sealed record Record(Entry? Value,string? Hash);
    private static string RegistryAt(string root)=>Path.Combine(root,"installation.json");
    private static Record Read(string root)
    {
        string path=RegistryAt(root);
        if(!Present(path)) return new(null,null);
        string before=Hash(path);
        using var doc=Document(path);
        var e=ReadEntry(doc.RootElement);
        Check(Same(before,Hash(path)),"读取时登记已变，请重新核对。");
        return new(e,before);
    }

    private sealed record Candidate(string Path,string Version,Entry? Old=null,bool Recover=false,bool Missing=false,string Error="")
    {
        public override string ToString()=>Version+"    "+Path+(Error!=""?"    [请核对]":Recover?"    [待恢复登记]":"");
    }
    private sealed record Scan(Record Current,List<Candidate> Items,List<string> Warnings,string Portable,string Notice,string Manual)
    {
        internal bool Fresh=>Items.Count==0 && Warnings.Count==0;
    }

    // Only the last completed transaction can supply recovery evidence.
    private static Entry? Receipt(string root)
    {
        if(Attributes(root)==null) return null;
        var last=new DirectoryInfo(root).EnumerateFiles("installation.pending.*.done")
            .OrderByDescending(f=>f.LastWriteTimeUtc).FirstOrDefault();
        if(last==null) return null;
        using var doc=Document(last.FullName);
        var json=doc.RootElement;
        if(json.TryGetProperty("entry",out var saved)) {
            var e=ReadEntry(saved);
            Check(!e.Removed,"最后一次操作已停用程序，请先恢复原登记。");
            return e;
        }
        throw new IOException("上次操作没有完整的登记，保留原程序和资料。");
    }
}
