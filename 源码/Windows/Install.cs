using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace Beaver;

// Unregistered public ZIPs never supply launch authority or shortcut ownership.
internal static partial class Install
{
    private static readonly string Base=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
    private static readonly string State=Path.Combine(Base,Name);
    private static readonly string Source=Path.TrimEndingDirectorySeparator(Path.GetFullPath(AppContext.BaseDirectory));
    private static string Initial {
        get {
            foreach(string drive in new[]{@"D:\",@"E:\"}) {
                try {
                    var disk=new DriveInfo(drive);
                    if(disk.IsReady && disk.DriveType==DriveType.Fixed && !Directory.Exists(Path.Combine(drive,Name)))
                        return Path.Combine(drive,Name);
                } catch(IOException) { }
            }
            return Path.Combine(Base,"Programs",Name);
        }
    }
    private static readonly string[] Folders={
        Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory,Environment.SpecialFolderOption.DoNotVerify),
        Environment.GetFolderPath(Environment.SpecialFolder.Programs,Environment.SpecialFolderOption.DoNotVerify)
    };
    private static readonly string Registry=Path.Combine(State,"installation.json");
    private static readonly string Pending=Path.Combine(State,"installation.pending");
    private static string Root(Entry e)=>e.Portable==""?State:Local(e.Portable);
    private static string Home(string root)=>Path.Combine(root,"工坊数据");
    internal static string Data=Home(State);
    private static string? selectedExe;
    internal static void StartSelected()
    {
        if(selectedExe!=null)
            Process.Start(new ProcessStartInfo(selectedExe){WorkingDirectory=Path.GetDirectoryName(selectedExe)!,UseShellExecute=true});
    }

    private static string Local(string path)
    {
        Check(path.Length>=3 && char.IsAsciiLetter(path[0]) && path[1]==':' && path[2]=='\\'
              && Path.IsPathFullyQualified(path),"请选择本机完整的程序目录。");
        path=Path.TrimEndingDirectorySeparator(path);
        Check(path.Length>3 && path[3..].Split('\\').All(ValidPart) && Same(path,Path.GetFullPath(path)),
              "请使用完整的子目录，不要使用磁盘根目录、别名或相对跳转。");
        var drive=new DriveInfo(path[..3]);
        Check((drive.DriveType is DriveType.Fixed or DriveType.Removable) && drive.IsReady,
              "磁盘离线或不是本地磁盘，请连接原磁盘。\n"+path);
        string dir=path[..3];
        foreach(string part in path[3..].Split('\\')) {
            dir=Path.Combine(dir,part);
            var attr=Attributes(dir);
            Check(attr==null || attr.Value.HasFlag(FileAttributes.Directory),"目录位置已被文件占用。\n"+dir);
        }
        return path;
    }

    private static bool Overlap(string a,string b)=>Same(a,b) ||
        a.StartsWith(b+"\\",StringComparison.OrdinalIgnoreCase) || b.StartsWith(a+"\\",StringComparison.OrdinalIgnoreCase);
    private static void Guard()
    {
        Local(State);
        Check(!Present(Pending),"上次安装中断。请保留原程序、备份和登记，按以下记录核对后再继续。\n"+Pending);
    }
    private static bool HasData(string root)
    {
        Local(Home(root));
        return Present(Path.Combine(root,"data.used")) || Attributes(Path.Combine(root,"受管安装"))!=null ||
            Attributes(Path.Combine(root,"日记运行"))!=null || Attributes(Path.Combine(root,"日记数据"))!=null ||
            (Attributes(Home(root))!=null &&
            Directory.EnumerateFileSystemEntries(Home(root)).Any());
    }
    private static bool CheckData(string root)
    {
        string home=Local(Home(root));
        Local(Path.Combine(root,"受管安装"));
        Local(Path.Combine(root,"日记运行","Windows","浏览器数据"));
        Local(Path.Combine(root,"日记数据"));
        Local(Path.Combine(home,"WebView"));
        Check(!Present(Path.Combine(home,".freeze")),"资料尚在切换，请先核对。\n"+home);
        string db=Path.Combine(home,"legion.sqlite3");
        bool used=Present(Path.Combine(root,"data.used")) || Present(Path.Combine(home,".ready"));
        if(!Present(db)) {
            Check(!used && (!Directory.Exists(home) || !Directory.EnumerateFileSystemEntries(home).Any()) &&
                Attributes(Path.Combine(root,"受管安装"))==null &&
                Attributes(Path.Combine(root,"日记运行"))==null && Attributes(Path.Combine(root,"日记数据"))==null,
                "之前使用的资料库缺失，禁止另建空库。\n"+home);
            return false;
        }
        foreach(string suffix in new[]{"-wal","-shm","-journal"})
            if(Present(db+suffix)) { using var sidecar=ReadFile(db+suffix); }
        using var file=ReadFile(db);
        Span<byte> header=stackalloc byte[100];
        Check(file.Length>=100,"原资料库不完整，已暂停。\n"+home);
        file.ReadExactly(header);
        Check(header[..16].SequenceEqual("SQLite format 3\0"u8) &&
              System.Buffers.Binary.BinaryPrimitives.ReadInt32BigEndian(header[60..]) is 1 or 2 or 3 or 4,
              "原资料库格式或代次无法核准，保留原位置。\n"+home);
        return true;
    }

    internal static void Startup()
    {
        Guard();
        var e=Read(State).Value ?? throw new IOException("请先运行安装河狸工坊.exe，核对安装位置。");
        Check(!e.Removed && Same(Local(e.Location),Source),"此副本没有接管权，请从登记目录打开河狸工坊。");
        if(e.Portable!="") {
            string prior=Root(e);
            Check(!Overlap(Source,prior) && !Overlap(State,prior) && CheckData(prior)
                  && Attributes(Home(State))==null, "原便携资料已移动或存在多处资料，禁止另建空库。");
        }
        Check(Verify(Source,e.Package).Revision==Build,"启动程序与当前登记不一致。");
        Data=Home(Root(e));
        string marker=Path.Combine(State,"data.used");
        if(CheckData(Root(e)) && !Present(marker)) File.WriteAllText(marker,DateTime.UtcNow.ToString("O"));
    }

    private static string Link(int index)=>Path.Combine(Local(Folders[index]),Name+".lnk");
    private static dynamic OpenLink(string path)
    {
        Type type=Type.GetTypeFromProgID("WScript.Shell") ?? throw new IOException("快捷方式组件不可用。");
        dynamic shell=Activator.CreateInstance(type)!;
        return shell.CreateShortcut(path);
    }
    private static bool Ours(string path,Entry? old,int index)
    {
        if(old==null || old.Links[index]=="" || !Present(path) || !Same(Hash(path),old.Links[index])) return false;
        dynamic link=OpenLink(path);
        return Same((string)link.TargetPath,Path.Combine(old.Location,Exe)) && Same((string)link.WorkingDirectory,old.Location)
            && string.IsNullOrEmpty((string)link.Arguments);
    }

    private static Scan Discover(Package source,string? manual=null)
    {
        Guard();
        var current=Read(State);
        var items=new List<Candidate>();
        var warnings=new List<string>();
        var paths=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var portable="";
        var notes=new List<string>();
        var recovered=current.Value==null?Receipt(State):null;
        var owned=current.Value??recovered;
        if(owned!=null) paths.Add(owned.Location);
        foreach(var folder in new[]{Name,"BeaverWorkshop"}) {
            foreach(string parent in new[]{Path.Combine(Base,"Programs"),Base}) {
                string dir=Local(Path.Combine(parent,folder));
                if(!Same(dir,State) && !Same(dir,Source) && Attributes(dir)!=null &&
                    (Present(Path.Combine(dir,Exe)) || Present(Path.Combine(dir,ListFile)) || Present(Path.Combine(dir,Dll)))) paths.Add(dir);
            }
        }
        foreach(string folder in Folders) {
            try {
                Local(folder);
                if(Attributes(folder)==null) continue;
                foreach(string path in Directory.EnumerateFiles(folder,Name+"*.lnk")
                        .Concat(Directory.EnumerateFiles(folder,"BeaverWorkshop*.lnk"))) {
                    try {
                        using(var file=ReadFile(path)) { }
                        dynamic shortcut=OpenLink(path);
                        string fileName=(string)shortcut.TargetPath;
                        if(!Same(Path.GetFileName(fileName),Exe)) {
                            warnings.Add("其他或不明工坊入口已保留。\n"+path);
                            continue;
                        }
                        string dir=Local(Path.GetDirectoryName(fileName)??"");
                        paths.Add(dir);
                    } catch(Exception e) { warnings.Add("原快捷方式无法核准，已保留。"+e.Message); }
                }
            } catch(Exception e) { warnings.Add("原入口位置无法核准。"+e.Message); }
        }
        if(Attributes(Path.Combine(Source,"工坊数据"))!=null)
            warnings.Add("安装包中含旧资料，已保留。请使用单独解压的完整安装包。");
        if(manual!=null) paths.Add(Local(manual));
        foreach(string path in paths) {
            string version="版本待核";
            try {
                string dir=Local(path);
                var old=owned!=null && Same(owned.Location,dir)?owned:null;
                if(old is {Removed:true}) {
                    Check(Attributes(dir)==null && Same(old.Package,source.Digest),"停用目录或安装清单已变化。");
                    CheckData(Root(old));
                    items.Add(new(dir,Series+Build,old));
                    continue;
                }
                version=VersionAt(dir);
                int rev=Revision(version);
                if(rev<Build) {
                    Check(old==null && !Same(dir,Source),"原登记和旧程序不匹配。");
                    using(ReadFile(Path.Combine(dir,Exe))) { }
                    using var dll=ReadFile(Path.Combine(dir,Dll));
                    var meta=FileVersionInfo.GetVersionInfo(Path.Combine(dir,Dll));
                    Check(meta.ProductName==Name && meta.ProductVersion==version && Present(Path.Combine(dir,"core","panel.py")),
                          "无法核准旧版产品。");
                    notes.Add("保留旧解压版 "+version+"  "+dir+"。请先退出旧程序。");
                    CheckRunning(dir,dir);
                    if(owned==null && Attributes(Home(dir))!=null) {
                        Check(CheckData(dir) && !Overlap(State,dir) && Attributes(Home(State))==null && !HasData(State)
                              && (portable=="" || Same(portable,dir)),
                              "发现多处或不完整资料，不自动合并。");
                        portable=dir;
                    }
                    continue;
                }
                Check(old!=null && Same(old.Package,source.Digest),"未登记或与本包不同的副本，未接管。");
                var valid=Verify(dir,old!.Package,recovered==null);
                CheckData(Root(old));
                items.Add(new(dir,version,old,recovered!=null,valid.Missing));
            } catch(Exception ex) { items.Add(new(path,version,Error:ex.Message)); }
        }
        if(owned==null) {
            if(Present(Path.Combine(State,"data.used")) || Attributes(Path.Combine(State,"受管安装"))!=null ||
               (Directory.Exists(State) && Directory.EnumerateFiles(State,"installation.*.bak").Any()))
                warnings.Add("原安装登记缺失，请恢复原记录，未接管资料。");
            else if(HasData(State)) {
                Check(CheckData(State),"旧资料不完整，未另建空库。");
                notes.Add("沿用公开版资料。");
            } else if(Attributes(Path.Combine(Base,"LegionOpen","legion.sqlite3"))!=null)
                warnings.Add("存在独立旧资料，请核对原程序和目录，不自动合并。");
        }
        if(portable!="" || (owned==null && HasData(State)))
            notes.Add("首次打开会备份并升级旧库，暂停新单，需重新采用分工和授权。");
        return new(current,items,warnings,portable,string.Join(Environment.NewLine,notes),manual??"");
    }

    private static string[] UpdateLinks(Switch change,string id,Entry? old,string target,bool[] enabled)
    {
        var links=new[]{"",""};
        for(int i=0;i<2;i++) {
            string path=Link(i);
            string holding=Same(path[..3],State[..3])?State:Folders[i];
            string temp=Path.Combine(holding,".beaver-"+id+"-"+i+".lnk");
            if(Present(path)) {
                if(Ours(path,old,i)) {
                    if(enabled[i]) links[i]=old!.Links[i];
                    else change.MoveFile(path,temp+".bak",old!.Links[i]);
                    continue;
                }
                Check(!enabled[i],"同名入口已变化，未覆盖，请重新核对。");
                continue;
            } else if(enabled[i]) {
                Check(old==null || old.Links[i]=="",
                      "原入口已变化，请重新核对。");
            }
            if(enabled[i]) {
                Directory.CreateDirectory(Folders[i]);
                string exe=Path.Combine(target,Exe);
                Check(!Present(temp),"暂存入口已存在，未覆盖。");
                try {
                    dynamic shortcut=OpenLink(temp);
                    shortcut.TargetPath=exe;
                    shortcut.WorkingDirectory=target;
                    shortcut.IconLocation=exe+",0";
                    shortcut.Save();
                    dynamic saved=OpenLink(temp);
                    Check(Same((string)saved.TargetPath,exe) && Same((string)saved.WorkingDirectory,target)
                        && ((string)saved.IconLocation).StartsWith(exe+",",StringComparison.OrdinalIgnoreCase)
                        && string.IsNullOrEmpty((string)saved.Arguments),"快捷方式核对失败。");
                    links[i]=Hash(temp);
                    change.MoveFile(temp,path,links[i],temp+".bak");
                } catch {
                    // Temp has a unique name. Do not remove or overwrite an unverified link.
                    if(Present(temp)) File.Move(temp,temp+".bak");
                    throw;
                }
            }
        }
        return links;
    }

    private static void CheckRunning(string target,string root)
    {
        foreach(string file in new[]{Path.Combine(target,Exe),Path.Combine(target,"runtime","python.exe"),
            Path.Combine(root,"日记运行","Windows","BeaverDiary.exe")}) {
            if(!Present(file)) continue;
            try { using var handle=File.Open(file,FileMode.Open,FileAccess.Read,FileShare.None); }
            catch(IOException) { throw new IOException("工坊、日记或相关程序正在使用文件，请退出后重试。\n"+file); }
        }
    }

    private static void Apply(Scan shown,Candidate? selected,Package source,string destination,bool[] enabled,bool launch,bool remove)
    {
        Entry? old=selected?.Old;
        bool fresh=old==null;
        string target=Local(destination);
        Check(fresh?shown.Fresh:Same(old!.Location,target),"请先核对原安装位置，不能改装到别处。");
        Check(!Overlap(target,Source) && !Overlap(target,State) && (shown.Portable=="" || !Overlap(target,shown.Portable)) &&
              !Overlap(target,Home(Path.Combine(Base,Name))) && !Overlap(target,Path.Combine(Base,"LegionOpen")),
              "请从单独解压的安装包操作，程序、安装包和资料须分别存放。");
        string root=old==null?(shown.Portable==""?State:shown.Portable):Root(old);
        Check(!Overlap(target,root),"程序不能放进资料目录。");
        bool installed=old is {Removed:false};
        if(!remove) Check(!string.IsNullOrWhiteSpace(CoreWebView2Environment.GetAvailableBrowserVersionString()),"请先安装 WebView2。");
        Check(!remove || installed && selected is {Recover:false,Missing:false},"该程序未完整登记，未卸载。");
        if(!installed) Check(Attributes(target)==null,"所选目录已存在，请另选未占用的程序目录。");
        CheckRunning(target,root);
        string id=Guid.NewGuid().ToString("N");
        string staged=target+".准备-"+id,backup=target+(remove?".已停用-":".上一版-")+id;
        string pending=Pending;
        long size=remove?0:source.Files.Keys.Append(ListFile).Sum(k=>new FileInfo(Path.Combine(Source,k)).Length);
        Check(new DriveInfo(target[..3]).AvailableFreeSpace>size+32L*1024*1024 &&
            new DriveInfo(State[..3]).AvailableFreeSpace>4L*1024*1024,"磁盘空间不足，未切换程序。");
        // Re-check the evidence after the user decision, before creating any files.
        var now=Discover(source,selected?.Path??(shown.Manual==""?null:shown.Manual));
        Check(shown.Current.Hash==now.Current.Hash && shown.Portable==now.Portable && shown.Notice==now.Notice &&
            (fresh?now.Fresh:now.Items.Any(c=>c.Old!=null && Same(c.Path,target) &&
                c.Old.Package==old!.Package && c.Old.Portable==old.Portable && c.Old.Removed==old.Removed &&
                c.Recover==selected!.Recover && c.Missing==selected.Missing)),
              "程序、资料或登记已变，请重新核对。");
        CheckRunning(target,root);
        if(!fresh || HasData(root)) CheckData(root);
        if(fresh && root!=State) CheckRunning(root,root);
        Directory.CreateDirectory(State);
        var change=new Switch();
        bool createdStage=false;
        SaveNew(pending,new {target,staged,backup,old,hash=source.Digest,id,remove,
            current=shown.Current.Hash,links=Folders});
        try {
            if(!remove) {
                Check(Attributes(staged)==null,"程序暂存位置已被占用。");
                Directory.CreateDirectory(staged);
                createdStage=true;
                Local(staged);
                foreach(string name in source.Files.Keys.Append(ListFile)) {
                    string dest=Path.Combine(staged,name);
                    Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
                    File.Copy(Path.Combine(Source,name),dest);
                }
                Verify(staged,source.Digest);
            }
            Local(target);
            CheckRunning(target,root);
            if(!fresh || HasData(root)) CheckData(root);
            if(fresh && root!=State) {
                CheckRunning(root,root);
                Check(!HasData(State) && Attributes(Home(State))==null && CheckData(root),"资料位置已变化。");
            }
            if(installed) {
                Verify(target,old!.Package,selected!.Missing);
                change.MoveDir(target,backup);
            }

            if(!remove) {
                change.MoveDir(staged,target);
                Verify(target,source.Digest);
            }
            var links=UpdateLinks(change,id,old,target,enabled);
            var next=new Entry(target,remove?old!.Package:source.Digest,links,launch,remove,root==State?"":root);
            change.Record(Registry,shown.Current.Hash,id,next);
            string receipt=pending+"."+id+".receipt";
            SaveNew(receipt,new {entry=next,id,backup});
            change.MoveFile(receipt,pending+"."+id+".done",Hash(receipt));
            File.Move(pending,pending+"."+id+".committed");
        } catch(Exception ex) {
            try {
                change.Rollback();
                if(createdStage) DiscardStaging(staged,source);
                File.Move(pending,pending+"."+id+".rolledback");
            } catch(Exception failure) {
                throw new IOException("安装未完成，请保留现场并核对下列记录和备份。\n"+pending+"\n"+backup+"\n"+failure.Message,ex);
            }
            throw new IOException("本次切换已回退，原登记、程序和入口已保留。\n"+ex.Message,ex);
        }
        if(!remove && launch) selectedExe=Path.Combine(target,Exe);
    }

    internal static void Wizard()
    {
        try {
            Local(Source);
            var source=Verify(Source);
            Check(source.Revision==Build,"安装器与文件清单版本不匹配。");
            string? manual=null;
            while(true) {
                var scan=Discover(source,manual);
                string? next=ShowWizard(source,scan);
                if(next==null) return;
                manual=next;
            }
        } catch(Exception ex) { MessageBox.Show("未继续安装。请核对原程序及资料，原件保留。\n"+ex.Message,Name); }
    }

    private static string? ShowWizard(Package source,Scan scan)
    {
        using var form=new Form{Text="安装河狸工坊",Font=new Font("Microsoft YaHei UI",10),
            AutoScaleDimensions=new SizeF(96,96),AutoScaleMode=AutoScaleMode.Dpi,StartPosition=FormStartPosition.CenterScreen,
            ClientSize=new Size(648,scan.Items.Count>1?658:scan.Fresh?504:536),MinimumSize=new Size(485,365),AutoScroll=true,
            BackColor=SystemInformation.HighContrast?SystemColors.Window:WarmPaper,
            ForeColor=SystemInformation.HighContrast?SystemColors.WindowText:WarmInk};
        var layout=new TableLayoutPanel{Dock=DockStyle.Top,AutoSize=true,ColumnCount=1,Padding=new Padding(0,0,0,10)};
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        form.Controls.Add(layout);
        void Add(Control c) { c.Margin=new Padding(21,6,21,6);layout.Controls.Add(c); }
        FlowLayoutPanel Row()=>new(){Dock=DockStyle.Fill,AutoSize=true,WrapContents=true};
        Button ButtonFor(string label)=>new(){Text=label,AutoSize=true,Padding=new Padding(9,4,9,4)};
        var title=new InstallBanner(form.Font){Text=scan.Fresh?"安装河狸工坊  "+Series+Build:
            scan.Items.Count>1?"发现多处程序，请先选择一处核对":"核对河狸工坊安装位置"};
        Add(title);
        title.Margin=new Padding(0,0,0,10);
        var list=new ListBox{Dock=DockStyle.Fill,MinimumSize=new Size(0,82),HorizontalScrollbar=true,IntegralHeight=false,
                             AccessibleName="已发现的程序和版本"};
        foreach(var c in scan.Items) list.Items.Add(c);
        if(scan.Items.Count>1) Add(list);
        var location=new TableLayoutPanel{Dock=DockStyle.Fill,AutoSize=true,ColumnCount=2};
        location.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        location.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var path=new TextBox{Dock=DockStyle.Fill,ReadOnly=!scan.Fresh,AccessibleName="程序位置",Text=scan.Fresh?Initial:""};
        var browse=ButtonFor("更改位置");
        location.Controls.Add(path,0,0);
        if(scan.Fresh) location.Controls.Add(browse,1,0);
        var pathLabel=new Label{AutoSize=true,Text=scan.Fresh?"安装位置":"程序位置"};
        Add(pathLabel);
        pathLabel.Margin=new Padding(24,4,20,0);
        Add(location);
        location.Margin=new Padding(21,0,21,2);
        path.Anchor=AnchorStyles.Left|AnchorStyles.Right;
        path.Dock=DockStyle.None;
        path.BorderStyle=BorderStyle.FixedSingle;
        path.Margin=new Padding(3,6,3,6);
        var details=new RichTextBox{ReadOnly=true,DetectUrls=false,WordWrap=true,ScrollBars=RichTextBoxScrollBars.Vertical,
            AutoSize=false,MinimumSize=new Size(0,scan.Fresh?136:184),Dock=DockStyle.Fill,AccessibleName="版本、完整路径与资料位置"};
        Add(details);
        details.BorderStyle=BorderStyle.None;
        details.Margin=new Padding(25,5,24,5);
        if(!SystemInformation.HighContrast) {
            details.BackColor=WarmPaper;
            details.ForeColor=Color.FromArgb(83,69,51);
            path.BackColor=Color.FromArgb(253,249,241);
            list.BackColor=Color.FromArgb(255,252,246);
        }
        var choices=Row();
        var desktop=new CheckBox{Text="创建桌面快捷方式",AutoSize=true};
        var menu=new CheckBox{Text="添加到开始菜单",AutoSize=true};
        var launch=new CheckBox{Text="安装完成后启动河狸工坊",AutoSize=true};
        choices.Controls.AddRange([desktop,menu,launch]);
        Add(choices);
        var actions=Row();
        var apply=ButtonFor("安装");
        var open=ButtonFor("打开河狸工坊");
        var remove=ButtonFor("卸载并保留资料");
        var locate=ButtonFor("核对原目录");
        var cancel=ButtonFor("取消");
        actions.FlowDirection=FlowDirection.RightToLeft;
        actions.Controls.AddRange([open,apply,cancel,locate,remove]);
        actions.Padding=new Padding(0,6,0,0);
        foreach(Button button in new[]{browse,open,apply,cancel,locate,remove}) {
            button.Padding=new Padding(8,4,8,4);
            WarmButton(button,false);
        }
        if(!SystemInformation.HighContrast) remove.ForeColor=Color.FromArgb(145,56,28);
        Add(actions);
        cancel.DialogResult=DialogResult.Cancel;
        form.CancelButton=cancel;
        string? result=null;
        Candidate? selected=null;
        bool OwnOrFree(int index,Entry? old,CheckBox box)
        {
            try {
                string file=Link(index);
                bool exists=Present(file);
                bool owned=Ours(file,old,index);
                box.Enabled=!exists || owned;
                box.Checked=owned || (old==null && !exists);
                return box.Enabled;
            } catch { box.Checked=box.Enabled=false;return false; }
        }
        void SelectCandidate()
        {
            selected=scan.Items.Count==1?scan.Items[0]:list.SelectedItem as Candidate;
            var old=selected?.Old;
            if(!scan.Fresh) path.Text=selected?.Path??"";
            bool can=scan.Fresh || old!=null;
            bool same=old is {Removed:false} && selected!.Version==Series+Build;
            bool canOpen=same && !selected!.Recover && !selected.Missing;
            bool onDisk=old is {Removed:false};
            var messages=new List<string>();
            if(selected!=null) {
                messages.Add(selected.Version+"    "+selected.Path);
                if(selected.Error!="") messages.Add("无法接管，已保留原件。"+selected.Error);
                if(selected.Recover) messages.Add("安装登记缺失。请核实此处确为原程序，再恢复登记。");
                if(selected.Missing) messages.Add("同版组件缺失，只能从本包修复。");
            }
            if(can) {
                bool a=OwnOrFree(0,old,desktop),b=OwnOrFree(1,old,menu);
                if(!a || !b) messages.Add("无法核准的同名入口会保留，不覆盖或补建。");
                messages.Add("资料保留在 "+Home(old==null?(scan.Portable==""?State:scan.Portable):Root(old)));
                if(scan.Notice!="") messages.Add(scan.Notice);
                if(scan.Fresh) messages.Add("可输入本机可用盘的完整新目录。更改位置可选择上级文件夹。");
                if(onDisk && !same) messages.Add("将原地升级到 "+Series+Build+"，保留旧程序备份。");
                if(onDisk) messages.Insert(0,"升级或修复后保留原工单，新委托的授权需重新核对。");
            } else messages.Add("请核对原目录或接回原磁盘，不会另装一份。");
            messages.AddRange(scan.Warnings);
            details.Text=string.Join(Environment.NewLine,messages);
            if (scan.Fresh) {
                string info=details.Text;
                void ShowLocation() {
                    details.Text="安装到 "+path.Text+Environment.NewLine+info;
                    details.Select(0,0);
                    details.ScrollToCaret();
                }
                path.TextChanged+=(_,_)=>ShowLocation();
                ShowLocation();
            }
            details.SelectionStart=0;
            details.ScrollToCaret();
            launch.Checked=old?.Launch??true;
            choices.Visible=can;
            open.Visible=canOpen;
            apply.Visible=can;
            remove.Visible=onDisk && selected is {Recover:false,Missing:false};
            apply.Text=scan.Fresh?"安装":!onDisk?"原位重新安装":same?
                (selected!.Recover?"恢复登记并修复":"修复"):selected!.Recover?"恢复登记并升级":"升级";
            if(scan.Items.Count>1 && selected==null) title.Text="发现多处程序，请先选择一处核对";
            if(selected!=null) title.Text=canOpen?"已安装河狸工坊  "+selected.Version:
                old==null?"无法确认原安装":!onDisk?"原程序已停用":same?"核对已安装版本":"发现旧版河狸工坊";
            WarmButton(open,true);
            WarmButton(apply,!canOpen);
            title.Explain(scan.Fresh?"Windows  ·  "+Series+Build:
                selected==null?"按版本和完整路径核对，原资料不会合并":
                !can?"原程序和资料保持不变":same?"当前版本  "+selected.Version:
                onDisk?"当前 "+selected.Version+"  →  新版 "+Series+Build:"核对原目录与资料后再继续");
            form.AcceptButton=canOpen?open:scan.Fresh?apply:cancel;
            if(canOpen) form.ActiveControl=open;
        }
        list.SelectedIndexChanged+=(_,_)=>SelectCandidate();
        list.SelectedIndex=-1;
        SelectCandidate();
        form.Shown+=(_,_)=>{
            if(scan.Items.Count>1) { list.ClearSelected();form.ActiveControl=cancel; }
            else if(open.Visible) form.ActiveControl=open;
            else if(!scan.Fresh) form.ActiveControl=cancel;
            else { form.ActiveControl=apply; path.Select(0,0); path.ScrollToCaret(); }
        };
        browse.Click+=(_,_)=>{
            using var dlg=new FolderBrowserDialog{Description="选择安装位置的上级目录，可在文本框中修改文件夹名"};
            if(dlg.ShowDialog(form)==DialogResult.OK) path.Text=Path.Combine(dlg.SelectedPath,Name);
        };
        locate.Click+=(_,_)=>{
            using var dlg=new FolderBrowserDialog{Description="请选择原先安装河狸工坊的目录，不能选择下载解压副本",ShowNewFolderButton=false};
            if(dlg.ShowDialog(form)!=DialogResult.OK) return;
            try { result=Local(dlg.SelectedPath);form.Close(); }
            catch(Exception e) { MessageBox.Show(form,e.Message,Name); }
        };
        open.Click+=(_,_)=>{
            try {
                Guard();
                var entry=Read(State).Value;
                Check(selected?.Old!=null && entry is {Removed:false} && Same(entry.Location,selected.Path)
                    && Same(entry.Package,source.Digest),"登记已变，请重新核对。");
                Verify(selected!.Path,source.Digest);
                CheckData(Root(entry!));
                selectedExe=Path.Combine(selected.Path,Exe);
                form.Close();
            } catch(Exception e) { MessageBox.Show(form,e.Message,Name); }
        };
        void Execute(bool uninstall)
        {
            try {
                bool inherit=scan.Fresh && scan.Notice!="";
                if(uninstall || inherit || selected?.Recover==true) {
                    string question=uninstall?"仅停用所选程序及可核准的入口，保留资料和程序备份。":
                        inherit?scan.Notice+"\n确认继续安装并沿用所示资料？":"确认这是原程序目录，并在此处"+apply.Text+"？";
                    if(MessageBox.Show(form,question+"\n"+path.Text,Name,MessageBoxButtons.OKCancel,
                        MessageBoxIcon.Warning,MessageBoxDefaultButton.Button2)!=DialogResult.OK) return;
                }
                var enabled=uninstall?new[]{false,false}:new[]{desktop.Checked,menu.Checked};
                string previousTitle=title.Text;
                string previousNote=title.AccessibleDescription??"";
                form.UseWaitCursor=true;
                try {
                    title.Text=uninstall?"正在卸载…":"正在"+apply.Text+"…";
                    title.Explain("请稍候，完成后此窗口会自动关闭。");
                    title.Refresh();
                    Apply(scan,selected,source,path.Text,enabled,uninstall?selected!.Old!.Launch:launch.Checked,uninstall);
                } finally { form.UseWaitCursor=false;title.Text=previousTitle;title.Explain(previousNote); }
                form.Close();
            } catch(WebView2RuntimeNotFoundException) { MessageBox.Show(form,"需要 WebView2 才能显示主页。请通过微软官方在线或离线安装包补齐后重试。",Name); }
            catch(Exception e) { MessageBox.Show(form,e.Message,Name); }
        }
        apply.Click+=(_,_)=>Execute(false);
        remove.Click+=(_,_)=>Execute(true);
        form.ShowDialog();
        return result;
    }
}
