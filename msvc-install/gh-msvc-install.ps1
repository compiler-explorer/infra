param (
    [Parameter(Mandatory = $true)][string]$url
)
$ErrorActionPreference = "Stop"

# This script is very destructive and is designed to only be run on a GH action runner.
$download_path = "$Env:TEMP\download"
$full_install_root = "$Env:TEMP\full"
$archives = "$Env:TEMP\archives"
$edg_staging = "$Env:TEMP\edg"

function Download
{
    Param (
        [string] $url
    )

    $filepath = "$download_path/installer.exe"

    if (!(Test-Path -Path $filepath))
    {
        New-Item -ItemType Directory $download_path
        Invoke-WebRequest -Uri $url -OutFile $filepath
    }
}

function Install
{
    $installer = "$download_path/installer.exe"

    New-Item -ItemType Directory -Force "$full_install_root"
    Write-Host "Installating in : $full_install_root"
    # The VCTools workload is only here for cpfe.dll (see ZipAndUploadEdgFrontend): its required dependencies include
    # the IDE language service package that ships it, which none of the components below pull in.
    $process = Start-Process -Wait -PassThru -FilePath "$installer" -ArgumentList @("--quiet", "--wait",
        "--installPath", "$full_install_root",
        "--add", "Microsoft.VisualStudio.Workload.VCTools",
        "--add", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "--add", "Microsoft.VisualStudio.Component.VC.Tools.ARM64",
        "--add", "Microsoft.VisualStudio.Component.VC.Tools.ARM",
        "--add", "Microsoft.VisualStudio.Component.VC.ASAN"
    )
    # 3010 is success with a reboot pending, which a runner that's about to be thrown away never needs
    if ($process.ExitCode -notin 0, 3010)
    {
        Get-ChildItem -Path $Env:TEMP -Filter "dd_*_errors.log" | Get-Content
        throw "The Visual Studio installer failed with exit code $($process.ExitCode)"
    }
}

# cl.exe /BE checks the source with the EDG frontend, cpfe.dll, which Visual Studio ships with the IDE in
# Common7/IDE/VC/vcpackages rather than with the toolset. cl.exe finds it on PATH: vcvars puts that directory
# there, and CE's MSVC groups put the unpacked copy of this archive there with extraPath. cpfe.dll reads its
# message text from 1033/cpfeui.dll beside it: without that, diagnostics come out with blank messages.
function ZipAndUploadEdgFrontend
{
    Param (
        [string] $name
    )

    $vcpackages = "$full_install_root/Common7/IDE/VC/vcpackages"
    if (!(Test-Path -Path "$vcpackages/cpfe.dll") -or !(Test-Path -Path "$vcpackages/1033/cpfeui.dll"))
    {
        $instance = & "${Env:ProgramFiles(x86)}/Microsoft Visual Studio/Installer/vswhere.exe" -path $full_install_root -include packages -format json | ConvertFrom-Json
        $languageService = $instance.packages | Where-Object { $_.id -eq "Microsoft.VisualStudio.VC.Ide.LanguageService" }
        $state = if ($languageService) { "is installed ($($languageService.version))" } else { "isn't installed" }
        Write-Warning "No EDG frontend in this install, not packaging one. Microsoft.VisualStudio.VC.Ide.LanguageService, which ships it, $state"
        return
    }

    $staging = "$edg_staging/$name"
    New-Item -ItemType Directory -Force "$staging/1033"
    Copy-Item -Path "$vcpackages/cpfe.dll" -Destination $staging
    Copy-Item -Path "$vcpackages/1033/cpfeui.dll" -Destination "$staging/1033"

    New-Item -ItemType Directory -Force "$archives"
    & "7z.exe" a "$archives/edg-$name.zip" "$staging"
    Write-Host "Uploading EDG frontend $name ..."
    Write-S3Object -BucketName compiler-explorer -Key "opt-nonfree/msvc-edg/$name.zip" -File "$archives/edg-$name.zip"
    Write-Host "Uploaded EDG frontend $name !"
}

function ZipAndUpload
{
    Param (
        [string] $compilerVersion,
        [string] $productVersion
    )

    New-Item -ItemType Directory -Force "$archives"
    Rename-Item -Path "$full_install_root/VC/Tools/MSVC/$compilerVersion" -NewName "$compilerVersion-$productVersion"
    & "7z.exe" a "$archives/$compilerVersion-$productVersion.zip" "$full_install_root/VC/Tools/MSVC/$compilerVersion-$productVersion"
    Write-Host "Uploading $compilerVersion-$productVersion ..."
    Write-S3Object -BucketName compiler-explorer -Key "opt-nonfree/msvc/$compilerVersion-$productVersion.zip" -File "$archives/$compilerVersion-$productVersion.zip"
    Write-Host "Uploaded $compilerVersion-$productVersion !"
}

New-Item -ItemType Directory -Force "$full_install_root"

Download -url $url
Install

$dir = "$full_install_root/VC/Tools/MSVC"
Get-ChildItem $dir | Foreach-Object {
    $compilerVersion = $_.Name
    Write-Host "Compiler directory version: $compilerVersion"

    $compilerExeProductVersion = (Get-Item "$dir/$compilerVersion/bin/Hostx64/x64/cl.exe").VersionInfo.ProductVersionRaw
    Write-Host "Compiler exe version: $compilerExeProductVersion"

    ZipAndUpload -compilerVersion $compilerVersion -productVersion $compilerExeProductVersion
    ZipAndUploadEdgFrontend -name "$compilerVersion-$compilerExeProductVersion"
}
