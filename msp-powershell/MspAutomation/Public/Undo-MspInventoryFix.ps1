function Undo-MspInventoryFix {
    <#
    .SYNOPSIS
        Rolls back what Compare-MspInventory -Fix changed: puts the old field values back on a configuration it updated, and deactivates one it created, then reads each back.
    .DESCRIPTION
        For a row whose FixAction is Updated, each field in Before is replaced with its old value (a field that held nothing is put back as empty text, since a patch cannot remove a value). For a row whose
        FixAction is Created, activeFlag is set to false: the module never deletes a configuration, so the record stays and is marked inactive. Each configuration is then read again and Restored is
        true only when the read shows the old values (or activeFlag false). Rows with any other FixAction are skipped. Supports -WhatIf and -Confirm.
    .PARAMETER ConnectWiseSession
        A session from Connect-ConnectWise.
    .PARAMETER Row
        Rows from Compare-MspInventory -Fix.
    .PARAMETER RunLog
        A run log file to append one rollback record per configuration to.
    .EXAMPLE
        $fixed | Undo-MspInventoryFix -ConnectWiseSession $cw -WhatIf
    .OUTPUTS
        One object per undone row: ConfigurationId, Action (Restored, Deactivated, WhatIf or Failed), Restored and Detail.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$ConnectWiseSession,
        [Parameter(Mandatory, ValueFromPipeline)][pscustomobject]$Row,
        [string]$RunLog
    )
    begin { $runId = [guid]::NewGuid().ToString('N').Substring(0, 12) }
    process {
        $action = [string](Get-MspProperty -InputObject $Row -Name 'FixAction' -Default '')
        if ($action -notin 'Created', 'Updated') { return }
        $id = [int]$Row.ConfigurationId
        $result = [ordered]@{ PSTypeName = 'MspAutomation.InventoryUndo'; ConfigurationId = $id; Action = 'Failed'; Restored = $false; Detail = '' }
        if (-not $PSCmdlet.ShouldProcess("ConnectWise configuration $id", $(if ($action -eq 'Created') { 'deactivate the configuration the fix created' } else { 'restore the old field values' }))) {
            $result.Action = 'WhatIf'
            return [pscustomobject]$result
        }
        try {
            $back = $null
            if ($action -eq 'Created') {
                $null = Update-ConnectWiseConfiguration -Session $ConnectWiseSession -Id $id -Active $false -Confirm:$false
                $result.Action = 'Deactivated'
                $back = Get-ConnectWiseConfiguration -Session $ConnectWiseSession -Id $id
                $result.Restored = ($null -ne $back -and (Get-MspProperty -InputObject $back -Name 'activeFlag' -Default $true) -eq $false)
            }
            else {
                $args2 = @{ Session = $ConnectWiseSession; Id = $id; Confirm = $false }
                $before = $Row.Before
                foreach ($field in @($before.Keys)) {
                    $old = $before[$field]
                    switch ($field) {
                        'name' { $args2.Name = [string]$old }
                        'osType' { $args2.OsType = [string]$old }
                        'activeFlag' { $args2.Active = [bool]$old }
                    }
                }
                $null = Update-ConnectWiseConfiguration @args2
                $result.Action = 'Restored'
                $back = Get-ConnectWiseConfiguration -Session $ConnectWiseSession -Id $id
                $result.Restored = ($null -ne $back)
                foreach ($field in @($before.Keys)) {
                    $now = Get-MspProperty -InputObject $back -Name $field -Default $null
                    $old = $before[$field]
                    if (-not (Test-MspSameFieldValue -Desired $(if ($old -is [bool]) { $old } else { [string]$old }) -Actual $now)) { $result.Restored = $false }
                }
            }
        }
        catch { $result.Detail = ConvertTo-MspSafeText -Text $_.Exception.Message }
        Write-MspRunLog -Path $RunLog -RunId $runId -FunctionName 'Undo-MspInventoryFix' -Kind rollback -Target "configuration $id" -Action 'rollback' -Result $(if ($result.Restored) { 'success' } else { 'failure' }) -Reason $result.Action
        [pscustomobject]$result
    }
}
