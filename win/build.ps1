param([string]$Batch)
$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$w=$PSScriptRoot
Set-Location $w
if($Batch -notmatch '^v[0-9]+$'){throw 'bad batch'}
$b="$w\$Batch"
if(Test-Path $b){throw 'exists'}
[void](New-Item -ItemType Directory $b)
tar -xf "$Batch.zip" -C $b
if($LASTEXITCODE){throw 'extract'}
$root="$b\BeaverWorkshop"
New-Item -Type Directory $root| Out-Null
foreach($line in Get-Content "$b\deps.sha256" -Encoding UTF8) {
 $h,$key=$line -split '  ',2
 $src="$w\base\BeaverWorkshop\$key"
 if((Get-FileHash -LiteralPath $src).Hash -ne $h){throw "dependency $key"}
 [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName("$root\$key"))
 [IO.File]::Copy($src,"$root\$key")
}
foreach($file in @('BeaverWorkshop.exe','BeaverWorkshop.deps.json','BeaverWorkshop.runtimeconfig.json','AppIcon.ico')){
 [IO.File]::Copy("$w\base\BeaverWorkshop\$file","$root\$file")
}
$d="$root\BeaverWorkshop.deps.json"
[IO.File]::WriteAllText($d,[IO.File]::ReadAllText($d).Replace('BeaverWorkshop/0.1.18','BeaverWorkshop/0.2.0-dev.9'))
$src="$b\Windows"
$refs=foreach($dll in Get-ChildItem $root -Filter *.dll){
 try{[void][Reflection.AssemblyName]::GetAssemblyName($dll.FullName);'/r:"'+$dll.FullName+'"'}catch{}
}
$flags=@('/nostdlib+','/utf8output','/langversion:latest','/nullable:enable','/optimize+','/deterministic+','/target:winexe','/codepage:65001',("/win32icon:"+$src+"\AppIcon.ico"),("/resource:"+$src+"\BeaverArrow.png,Beaver.WarmArrow.png"),("/out:"+$root+"\BeaverWorkshop.dll"))
$files=foreach($file in @('Program.cs','QuietFrame.cs','WindowsProbe.cs','Version.cs')){'"'+$src+'\'+$file+'"'}
[IO.File]::WriteAllLines("$b\build.rsp",[string[]]((($flags -join ' ') -split ' (?=/)')+$refs+$files),[Text.UTF8Encoding]::new($true))
$env:TMP=$b;$env:TEMP=$b
& "$w\compiler\tasks\net472\csc.exe" /noconfig "@$b\build.rsp" 2>&1 | Tee-Object -FilePath "$b\compile.log"
if($LASTEXITCODE){throw 'compile'}
Copy-Item "$b\files\*" $root -Recurse
& "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /optimize+ "/out:$root\v3\beaver-host.exe" "$src\Bridge.cs"
if($LASTEXITCODE){throw 'bridge compile'}

$fx="$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319"
& "$fx\csc.exe" /nologo /target:exe /codepage:65001 "/r:$fx\WPF\UIAutomationClient.dll" "/r:$fx\WPF\UIAutomationTypes.dll" "/r:$fx\WPF\WindowsBase.dll" "/out:$root\v3\beaver-quit.exe" "$src\Window.cs"
if($LASTEXITCODE){throw 'window compile'}

& "$root\runtime\python.exe" -IB -X utf8 "$src\host_version.py" build $b
if($LASTEXITCODE){throw 'apphost metadata'}
