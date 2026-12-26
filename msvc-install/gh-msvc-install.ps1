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
    $process = Start-Process -Wait -PassThru -FilePath "$installer" -ArgumentList @("--quiet", "--wait",
        "--installPath", "$full_install_root",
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

# Downloads a package listed in the installer's catalog, checks its hash, and copies one file from it into $destination.
function ExtractFromVsPackage
{
    Param (
        [object] $package,
        [string] $file,
        [string] $destination
    )

    $payload = $package.payloads[0]
    $download = "$edg_staging/$($package.id)"
    New-Item -ItemType Directory -Force $download, $destination | Out-Null
    # A vsix is a zip, but Expand-Archive in Windows PowerShell insists on the extension
    Invoke-WebRequest -Uri $payload.url -OutFile "$download/payload.zip" -UseBasicParsing
    $hash = (Get-FileHash -Algorithm SHA256 "$download/payload.zip").Hash
    if ($hash -ne $payload.sha256)
    {
        throw "$($package.id) has SHA256 $hash, but the catalog says $($payload.sha256)"
    }
    Expand-Archive -Force -Path "$download/payload.zip" -DestinationPath "$download/unpacked"
    Copy-Item -Path "$download/unpacked/Contents/Common7/IDE/VC/vcpackages/$file" -Destination $destination
}

# cl.exe /BE checks the source with the EDG frontend, cpfe.dll, which Visual Studio ships with the IDE in
# Common7/IDE/VC/vcpackages rather than with the toolset. cl.exe finds it on PATH: vcvars puts that directory
# there, and CE's MSVC groups put the unpacked copy of this archive there with extraPath. cpfe.dll reads its
# message text from 1033/cpfeui.dll beside it: without that, diagnostics come out with blank messages.
#
# The Build Tools installer leaves out the IDE packages that ship these files, even with the VCTools workload that
# depends on them, but its catalog still says where to download them.
function StageEdgFrontend
{
    Param (
        [string] $catalogPath,
        [string] $staging
    )

    $packages = (Get-Content -Raw -Encoding UTF8 $catalogPath | ConvertFrom-Json).packages |
        Where-Object { $_.productArch -eq "x64" }
    $frontend = @($packages | Where-Object { $_.id -eq "Microsoft.VisualStudio.VC.Ide.LanguageService" })
    $messages = @($packages | Where-Object {
        $_.id -eq "Microsoft.VisualStudio.VC.Ide.LanguageService.Resources" -and $_.language -eq "en-US" })
    if ($frontend.Count -ne 1 -or $messages.Count -ne 1)
    {
        throw "Expected one package each for cpfe.dll and cpfeui.dll in $catalogPath, found $($frontend.Count) and $($messages.Count)"
    }

    ExtractFromVsPackage -package $frontend[0] -file "cpfe.dll" -destination $staging
    ExtractFromVsPackage -package $messages[0] -file "1033/cpfeui.dll" -destination "$staging/1033"
}

function ZipAndUploadEdgFrontend
{
    Param (
        [string] $name
    )

    # The runner image has its own Visual Studio, but not the Build Tools product
    $instance = & "${Env:ProgramFiles(x86)}/Microsoft Visual Studio/Installer/vswhere.exe" -all -prerelease -latest -products Microsoft.VisualStudio.Product.BuildTools -format json | ConvertFrom-Json
    if (!$instance)
    {
        throw "vswhere can't find the Build Tools install"
    }

    $staging = "$edg_staging/$name"
    StageEdgFrontend -catalogPath "$Env:ProgramData/Microsoft/VisualStudio/Packages/_Instances/$($instance.instanceId)/catalog.json" -staging $staging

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
