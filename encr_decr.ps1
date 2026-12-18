param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("enc", "decr")]
    [string] $Mode
)

$ErrorActionPreference = "Stop"

$rootPath = [System.IO.Path]::GetFullPath($PSScriptRoot).TrimEnd([char[]]@("\", "/"))
$rootPrefix = $rootPath + [System.IO.Path]::DirectorySeparatorChar
$manifestPath = Join-Path $rootPath ".encr_decr_manifest.json"

function Get-SafePath([string] $RelativePath) {
    if ([System.IO.Path]::IsPathRooted($RelativePath)) {
        throw "The manifest contains an absolute path; refusing to change files outside the project folder."
    }

    $fullPath = [System.IO.Path]::GetFullPath((Join-Path $rootPath $RelativePath))
    if (-not $fullPath.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "The manifest contains a path outside the project folder; refusing to continue."
    }
    return $fullPath
}

function Get-RelativePath([string] $FullPath) {
    return $FullPath.Substring($rootPrefix.Length)
}

function Get-FileSha256([string] $Path) {
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        return [System.BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace("-", "")
    }
    finally {
        $stream.Dispose()
        $algorithm.Dispose()
    }
}

try {
    if ($Mode -eq "enc") {
        if (Test-Path -LiteralPath $manifestPath) {
            throw "A rename manifest already exists. Run encr_decr.bat decr before encrypting again."
        }

        $files = @(Get-ChildItem -LiteralPath $rootPath -Filter "*.exe" -File -Recurse -Force | Sort-Object FullName)
        if ($files.Count -eq 0) {
            Write-Host "No .exe files were found under $rootPath."
            exit 0
        }

        $entries = @()
        $sequence = 1
        foreach ($file in $files) {
            do {
                $newName = "programs_{0:D5}.zip" -f $sequence
                $sequence++
                $newPath = Join-Path $file.DirectoryName $newName
            } while (Test-Path -LiteralPath $newPath)

            $entries += [pscustomobject]@{
                Original = Get-RelativePath $file.FullName
                Renamed  = Get-RelativePath $newPath
            }
        }

        $manifest = [pscustomobject]@{
            Version = 1
            Root    = $rootPath
            Files   = $entries
        }
        $manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $manifestPath -Encoding UTF8

        $renamedCount = 0
        foreach ($entry in $entries) {
            $source = Get-SafePath $entry.Original
            $target = Get-SafePath $entry.Renamed
            Move-Item -LiteralPath $source -Destination $target
            $renamedCount++
        }

        Write-Host "Renamed $renamedCount executable(s). Their original relative paths are saved in $manifestPath."
        Write-Host "Run encr_decr.bat decr to restore them. These .zip names are not archives or encryption."
        exit 0
    }

    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw "No manifest was found. Run encr_decr.bat enc first."
    }

    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    if ($manifest.Version -ne 1 -or -not $manifest.Files) {
        throw "The rename manifest is invalid or unsupported. No files were changed."
    }
    if (-not [string]::Equals([System.IO.Path]::GetFullPath([string]$manifest.Root).TrimEnd([char[]]@("\", "/")), $rootPath, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "This manifest belongs to a different folder. No files were changed."
    }

    $restorePlan = @()
    foreach ($entry in $manifest.Files) {
        $original = Get-SafePath ([string]$entry.Original)
        $renamed = Get-SafePath ([string]$entry.Renamed)
        $originalExists = Test-Path -LiteralPath $original -PathType Leaf
        $renamedExists = Test-Path -LiteralPath $renamed -PathType Leaf

        $identicalDuplicate = $false
        if ($originalExists -and $renamedExists) {
            $originalHash = Get-FileSha256 $original
            $renamedHash = Get-FileSha256 $renamed
            if ($originalHash -ne $renamedHash) {
                throw "Both the original and renamed file exist and contain different data: $original. Resolve this conflict before restoring."
            }
            $identicalDuplicate = $true
        }
        if (-not $originalExists -and -not $renamedExists) {
            throw "Neither the original nor renamed file exists: $original. No files were changed."
        }

        $restorePlan += [pscustomobject]@{
            Original = $original
            Renamed = $renamed
            NeedsMove = $renamedExists
            IdenticalDuplicate = $identicalDuplicate
        }
    }

    $restoredCount = 0
    foreach ($item in $restorePlan) {
        if ($item.NeedsMove) {
            if ($item.IdenticalDuplicate) {
                Remove-Item -LiteralPath $item.Renamed
            }
            else {
                Move-Item -LiteralPath $item.Renamed -Destination $item.Original
                $restoredCount++
            }
        }
    }

    Remove-Item -LiteralPath $manifestPath
    Write-Host "Restored $restoredCount executable(s) to their original names and relative paths."
}
catch {
    Write-Error $_
    Write-Host "If encryption stopped partway, run encr_decr.bat decr to restore files listed in the manifest."
    exit 1
}
