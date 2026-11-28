#Requires -Version 7.0
Set-StrictMode -Version Latest

# Private helpers first, then the exported functions. Each file holds one function.
foreach ($folder in 'Private', 'Public') {
    foreach ($file in Get-ChildItem -Path (Join-Path $PSScriptRoot $folder) -Filter '*.ps1' -File | Sort-Object Name) {
        . $file.FullName
    }
}

$script:MspModuleRoot = $PSScriptRoot
Export-ModuleMember -Function (Get-ChildItem -Path (Join-Path $PSScriptRoot 'Public') -Filter '*.ps1' -File | ForEach-Object BaseName)
