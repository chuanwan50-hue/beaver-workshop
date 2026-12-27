"""Native folder selection for the two verified standalone installers. No channel access."""
from pathlib import Path
import argparse,base64,ctypes,json,os,subprocess,sys
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import install

MAC=r'''
on run argv
    set purpose to item 1 of argv
    set detailText to item 2 of argv
    set mainButton to item 3 of argv
    set secondButton to item 4 of argv
    try
        if purpose is "folder" then
            set chosen to choose folder with prompt detailText
            return POSIX path of chosen
        end if
        set choices to {"取消", mainButton}
        if secondButton is not "" then set choices to {"取消", secondButton, mainButton}
        set proposed to button returned of (display dialog detailText buttons choices default button 1 cancel button 1 with title "河狸工坊")
        if proposed is mainButton then return "primary"
        if proposed is secondButton then return "secondary"
        return ""
    on error number -128
        return ""
    end try
end run
'''

WIN=r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$x=ConvertFrom-Json -InputObject $env:BEAVER_WIZARD_DIALOG
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
if($x[0] -eq 'folder'){
    $d=New-Object Windows.Forms.FolderBrowserDialog
    try{
        $d.Description=$x[1]
        $d.ShowNewFolderButton=$true
        if($d.ShowDialog() -eq 'OK'){[Console]::Write($d.SelectedPath)}
    }finally{$d.Dispose()}
    return
}
$form=New-Object Windows.Forms.Form
try{
    $form.Text='河狸工坊'
    $form.StartPosition='CenterScreen'
    $form.FormBorderStyle='FixedDialog'
    $form.MaximizeBox=$false
    $form.MinimizeBox=$false
    $form.AutoScaleMode='Dpi'
    $form.Font=New-Object Drawing.Font('Microsoft YaHei UI',10)
    $form.BackColor=[Drawing.Color]::FromArgb(250,247,239)
    $form.ForeColor=[Drawing.Color]::FromArgb(60,46,35)
    $form.ClientSize=New-Object Drawing.Size(540,260)
    $label=New-Object Windows.Forms.Label
    $label.SetBounds(22,18,496,166)
    $label.Text=$x[1]
    $label.UseMnemonic=$false
    $label.AutoEllipsis=$true
    $form.Controls.Add($label)
    function Add-WorkshopButton($left,$name,$result){
        $button=New-Object Windows.Forms.Button
        $button.SetBounds($left,198,148,40)
        $button.Text=$name
        $button.DialogResult=$result
        $button.FlatStyle='Flat'
        if($result -eq 'Yes'){
            $button.BackColor=[Drawing.Color]::FromArgb(59,44,32)
            $button.ForeColor=[Drawing.Color]::White
        }
        $form.Controls.Add($button)
        if($result -eq 'Cancel'){$form.CancelButton=$button;$form.AcceptButton=$button}
    }
    Add-WorkshopButton 22 '取消' 'Cancel'
    if($x[3]){Add-WorkshopButton 196 $x[3] 'No'}
    Add-WorkshopButton 370 $x[2] 'Yes'
    $result=$form.ShowDialog()
    if($result -eq 'Yes'){[Console]::Write('primary')}
    if($result -eq 'No'){[Console]::Write('secondary')}
}finally{$form.Dispose()}
"""

def dialog(purpose,body,primary='',secondary=''):
    args=[purpose,body,primary,secondary]
    opts={}
    if install.WIN:
        buf=ctypes.create_unicode_buffer(32768)
        install.require(0<ctypes.windll.kernel32.GetSystemDirectoryW(buf,len(buf))<len(buf),'未找到系统组件')
        engine=Path(buf.value)/'WindowsPowerShell/v1.0/powershell.exe'
        cmd=[engine,'-NoProfile','-NonInteractive','-STA','-EncodedCommand',base64.b64encode(WIN.encode('utf-16le')).decode()]
        opts.update(env=dict(os.environ,BEAVER_WIZARD_DIALOG=json.dumps(args)),creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        cmd=['/usr/bin/osascript','-e',MAC,*args]
    result=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,**opts)
    install.require(result.returncode==0,'系统选择窗口不可用，请在终端使用安装包中的文字入口。')
    raw=result.stdout.decode('utf-8-sig')
    return raw if install.WIN else raw.removesuffix('\n')

def select_install(location):
    p=install.checked(Path(location))
    if (p/'.beaver-isolated').exists():return p
    if p==p.parent or (p.exists() and any(p.iterdir())):p=p/'河狸工坊隔离版'
    return install.checked(p)

def select_base(action,ask=dialog):
    target=install.default()
    is_install=action=='install'
    marker=target/'.beaver-isolated'
    if is_install or marker.exists():
        message=('安装或升级河狸工坊。选择空文件夹、原隔离安装目录或其上级位置。' if is_install else
                 '选择已安装的河狸工坊。下一步只核对位置和版本，不会直接接入。')
        reply=ask('choice',message+'\n\n默认位置\n'+str(target),'使用默认位置','选择文件夹')
        if reply=='primary':return install.checked(target)
        if reply!='secondary':return None
    chosen=ask('folder','选择空目录或原隔离安装位置' if is_install else '选择含有“程序”和“资料”的隔离安装目录')
    if not chosen:return None
    if is_install:return select_install(chosen)
    base=install.checked(Path(chosen))
    if base.name in ('程序','资料') and (base.parent/'.beaver-isolated').is_file():base=base.parent
    return base

def verify(base):
    install.checked(base)
    marker=install.checked(base/'.beaver-isolated')
    install.require(marker.is_file() and marker.read_bytes()==install.TAG.encode(),'请选择隔离安装目录，不要选择解压包。')
    target=install.checked(base/'程序')
    manifest=install.inspect_tree(target)
    install.require(manifest==install.inspect_tree(HERE),'安装版本和当前解压包不同，请使用与已装版本一致的接入工具。')
    return target/install.APP

def install_here(base,ask=dialog):
    is_upgrade=(base/'.beaver-isolated').is_file()
    title='升级' if is_upgrade else '安装'
    message=f'确认{title}到以下目录？\n{base}\n\n如已接入，请先断开原版本并退出工坊。程序与资料分别存放，安装不会自动接入聊天。'
    if ask('choice',message,'确认'+title)!='primary':return False
    install.activate(base,HERE)
    app=verify(base)
    reply=ask('choice',f'{title}和校验已完成。\n\n{app}\n\n首次使用请先启动工坊，再从解压包打开“接入原聊天”。','启动工坊','查看安装目录')
    if reply=='primary':
        if install.WIN:subprocess.Popen([app/'BeaverWorkshop.exe'],cwd=app)
        else:subprocess.run(['/usr/bin/open',app],check=True)
    if reply=='secondary':
        if install.WIN:os.startfile(str(base))
        else:subprocess.run(['/usr/bin/open',base],check=True)
    return True

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--base',type=Path)
    parser.add_argument('--ask',action='store_true')
    args=parser.parse_args()
    if args.ask:
        install.require(args.base is None,'不能同时指定路径和询问路径')
        return install.main(['--ask'])
    if args.base is not None:
        return install.activate(install.checked(args.base),HERE)
    base=select_base('install')
    if base is not None:install_here(base)

if __name__=='__main__':
    os.umask(0o077)
    try:main()
    except (OSError,ValueError,RuntimeError,subprocess.CalledProcessError,EOFError) as e:
        print('安装或启动未完成。请保留现有程序和资料。',e)
        sys.exit(1)
