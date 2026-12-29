# Invoked only after the silent NSIS install on a disposable Windows runner.
param([string]$Executable, [string]$Packages, [string]$DisplayName)
$ErrorActionPreference = 'Stop'

$version = (Get-Item -LiteralPath $Executable).VersionInfo
if ($version.ProductName -ne $DisplayName -or $version.FileDescription -ne $DisplayName -or
    $version.CompanyName -ne $DisplayName) {
    throw "Unexpected Windows executable metadata for $Executable"
}
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$DisplayName"
$entry = Get-ItemProperty -LiteralPath $key
if ($entry.DisplayName -ne $DisplayName -or $entry.Publisher -ne $DisplayName -or
    $entry.MainBinaryName -ne (Split-Path $Executable -Leaf)) {
    throw "Unexpected uninstall entry in $key"
}
$shell = New-Object -ComObject Shell.Application
foreach ($folder in 'DesktopDirectory', 'Programs') {
    $directory = [Environment]::GetFolderPath($folder)
    $link = Join-Path $directory "$DisplayName.lnk"
    if (!(Test-Path -LiteralPath $link -PathType Leaf)) {
        throw "Missing shortcut $link"
    }
    # WScript.Shell can round-trip CJK paths through the runner's ANSI codepage.
    $item = $shell.NameSpace($directory).ParseName("$DisplayName.lnk")
    $target = $item.GetLink.Path
    if (!$target -or $target -ne $Executable) {
        throw "Shortcut $link targets '$target', expected '$Executable'"
    }
}

# Inspect the actual MSI database. A successful English build can still lose CJK characters.
$installer = New-Object -ComObject WindowsInstaller.Installer
foreach ($language in 'zh-CN', 'en-US') {
    $file = Get-ChildItem -LiteralPath $Packages -Filter "Cloud-NTE-*-windows-x64-$language.msi"
    if (@($file).Count -ne 1) { throw "Expected one $language MSI" }
    $database = $installer.OpenDatabase($file.FullName, 0)
    $view = $database.OpenView('SELECT `Value` FROM `Property` WHERE `Property` = ''ProductName''')
    $view.Execute()
    if ($view.Fetch().StringData(1) -ne $DisplayName) { throw "Incorrect ProductName in $file" }
    $view.Close()
}
Write-Output "NSIS, shortcuts, uninstall entry and both MSI languages match $DisplayName"
