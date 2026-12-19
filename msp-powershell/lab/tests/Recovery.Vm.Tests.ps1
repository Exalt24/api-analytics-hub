#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: breaks one protected system file on the running Windows Server guest and checks that sfc names it, repairs it from the component store and leaves it byte for byte as it was.
# Run with: ./lab/Invoke-WindowsLab.ps1 -Phase Verify
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    $script:quick = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Recovery.ps1' -Mode Quick }
    $script:dism = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Recovery.ps1' -Mode Dism }
}

Describe 'a damaged protected system file, repaired with sfc' {
    It 'was intact before the damage, as sfc /verifyfile says' {
        ($script:quick.Facts | Where-Object Name -EQ 'file-was-intact-before').Status | Should -Be 'Verified'
    }
    It 'really changed on disk when it was damaged (the SHA256 differs from the original)' {
        $script:quick.DamagedSha256 | Should -Not -Be $script:quick.OriginalSha256
        ($script:quick.Facts | Where-Object Name -EQ 'damage-changed-the-file').Status | Should -Be 'Verified'
    }
    It 'is named as corrupt by sfc /verifyfile' {
        ($script:quick.Facts | Where-Object Name -EQ 'sfc-verifyfile-names-the-damage').Status | Should -Be 'Verified'
    }
    It 'is repaired by sfc /scanfile, and the file reads back byte for byte the same as the original' {
        ($script:quick.Facts | Where-Object Name -EQ 'sfc-scanfile-reports-repair').Status | Should -Be 'Verified'
        $script:quick.RepairedSha256 | Should -Be $script:quick.OriginalSha256
        ($script:quick.Facts | Where-Object Name -EQ 'size-equals-the-original').Status | Should -Be 'Verified'
    }
    It 'reports every fact Verified' {
        @($script:quick.Facts | Where-Object Status -NE 'Verified') | Should -HaveCount 0
    }
}

Describe 'the component store, read with DISM' {
    It 'answers /CheckHealth and /ScanHealth with exit code 0 and says no component store corruption was detected' {
        @($script:dism.Facts | Where-Object Status -NE 'Verified') | Should -HaveCount 0
        $script:dism.ScanHealth | Should -Match 'No component store corruption detected'
    }
}
