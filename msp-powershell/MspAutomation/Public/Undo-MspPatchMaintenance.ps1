function Undo-MspPatchMaintenance {
    <#
    .SYNOPSIS
        The undo of a patch run's one reversible change: cancels the maintenance window the run set on a device and reads the device back to prove it.
    .DESCRIPTION
        Take the results of Invoke-MspPatchOrchestration (or give device ids): every device whose result says a maintenance window was set and not proven cancelled has it cancelled
        (DELETE /v2/device/{id}/maintenance) and the device read again. An installed patch cannot be undone: NinjaOne's saved API file has no uninstall route, so the undo of a patch is the client's own
        recovery (a restore or a re-image), not something this module does. Supports -WhatIf and -Confirm.
    .PARAMETER Session
        A session from Connect-NinjaOne with the management scope.
    .PARAMETER Result
        Results from Invoke-MspPatchOrchestration.
    .PARAMETER DeviceId
        Device ids to cancel maintenance on directly.
    .PARAMETER RunLog
        A run log file to append one rollback record per device to.
    .EXAMPLE
        $run | Undo-MspPatchMaintenance -Session $ninja -WhatIf
    .OUTPUTS
        One object per device: DeviceId, Cleared (read back) and Detail.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(ValueFromPipeline)][pscustomobject[]]$Result,
        [ValidateRange(1, [int]::MaxValue)][int[]]$DeviceId,
        [string]$RunLog
    )
    begin { $ids = [System.Collections.Generic.List[int]]::new(); $runId = [guid]::NewGuid().ToString('N').Substring(0, 12) }
    process {
        foreach ($r in @($Result)) {
            if ($null -eq $r) { continue }
            if ([bool](Get-MspProperty -InputObject $r -Name 'MaintenanceSet' -Default $false) -and (Get-MspProperty -InputObject $r -Name 'MaintenanceCleared' -Default $null) -ne $true) { $ids.Add([int]$r.DeviceId) }
        }
    }
    end {
        foreach ($id in @($DeviceId)) { if ($id -gt 0 -and -not $ids.Contains($id)) { $ids.Add($id) } }
        foreach ($id in $ids) {
            $cleared = $false
            $detail = ''
            if ($PSCmdlet.ShouldProcess("device $id", 'cancel the maintenance window')) {
                try { $cleared = [bool](Clear-NinjaDeviceMaintenance -Session $Session -DeviceId $id -Confirm:$false) }
                catch { $detail = ConvertTo-MspSafeText -Text $_.Exception.Message }
            }
            else { $detail = 'WhatIf' }
            if ($detail -ne 'WhatIf') { Write-MspRunLog -Path $RunLog -RunId $runId -FunctionName 'Undo-MspPatchMaintenance' -Kind rollback -Target "device $id" -Action 'rollback' -Result $(if ($cleared) { 'success' } else { 'failure' }) -Reason 'maintenance-cancel' }
            [pscustomobject]@{ PSTypeName = 'MspAutomation.UndoResult'; DeviceId = $id; Cleared = $cleared; Detail = $detail }
        }
    }
}
