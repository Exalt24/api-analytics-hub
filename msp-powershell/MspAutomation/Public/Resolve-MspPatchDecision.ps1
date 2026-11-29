function Resolve-MspPatchDecision {
    <#
    .SYNOPSIS
        Applies the patch approval policy to patches as NinjaOne listed them and says, for each, whether the policy allows it, holds it for a person, or blocks it.
    .DESCRIPTION
        From the policy's approval rules for the kind (os or software), tried in this order, the first that matches decides: blocked (Decision Blocked), hold (Hold, waits for a person), auto (Allowed).
        A patch that matches none is held (reason no-rule), never allowed, so a new patch type waits for a person. A matcher holds a list of types and a list of severities (the impact, for a software
        patch); it matches when every list it has contains the patch's value, without regard to case.
        This is the policy's reading only. NinjaOne's saved API file has no route that approves or rejects a patch, so nothing here changes a patch's status in NinjaOne.
    .PARAMETER Patch
        Patch objects from Get-NinjaDevicePatch.
    .PARAMETER Kind
        Os (the default) or Software.
    .PARAMETER Policy
        A patch policy object. Defaults to the module's data/patch_policy.json.
    .EXAMPLE
        Get-NinjaDevicePatch -Session $ninja -DeviceId 12 | Resolve-MspPatchDecision | Format-Table Id, Type, Severity, Decision, Reason
    .OUTPUTS
        One object per patch: Id, Name, Type, Severity, Status, Decision (Allowed, Hold or Blocked) and Reason (auto, hold, blocked or no-rule).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory, ValueFromPipeline)][pscustomobject]$Patch,
        [ValidateSet('Os', 'Software')][string]$Kind = 'Os',
        [pscustomobject]$Policy
    )
    begin {
        if (-not $PSBoundParameters.ContainsKey('Policy')) { $Policy = Get-MspDataFile -Name patch }
        $rules = $Policy.approval.($Kind.ToLowerInvariant())
    }
    process {
        $row = ConvertTo-MspPatchRow -Patch $Patch -Kind $Kind
        $decision, $reason = 'Hold', 'no-rule'
        if (@($rules.blocked | Where-Object { Test-MspPatchMatcher -Matcher $_ -Type $row.Type -Severity $row.Severity }).Count -gt 0) { $decision, $reason = 'Blocked', 'blocked' }
        elseif (@($rules.hold | Where-Object { Test-MspPatchMatcher -Matcher $_ -Type $row.Type -Severity $row.Severity }).Count -gt 0) { $decision, $reason = 'Hold', 'hold' }
        elseif (@($rules.auto | Where-Object { Test-MspPatchMatcher -Matcher $_ -Type $row.Type -Severity $row.Severity }).Count -gt 0) { $decision, $reason = 'Allowed', 'auto' }
        $row | Add-Member -NotePropertyName Decision -NotePropertyValue $decision -PassThru | Add-Member -NotePropertyName Reason -NotePropertyValue $reason -PassThru
    }
}
