function Get-MspNow {
    <#
    .SYNOPSIS
        The current time. The one place the module reads the clock for a decision, so a test can replace it.
    #>
    [CmdletBinding()]
    [OutputType([datetimeoffset])]
    param()
    return [datetimeoffset]::UtcNow
}

function ConvertTo-MspSafeText {
    <#
    .SYNOPSIS
        Cuts a text down for the run log and for a step's detail: a bearer or basic credential, a password or secret assignment and a control character are removed, and it is cut to 300 characters.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [AllowNull()][AllowEmptyString()][string]$Text,
        [ValidateRange(10, 2000)][int]$MaxLength = 300
    )
    if (-not $Text) { return '' }
    $clean = [regex]::Replace($Text, '(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}', '$1 [redacted]')
    $clean = [regex]::Replace($clean, '(?i)\b(password|passwd|secret|token|client_secret|api[_-]?key)\s*[:=]\s*\S+', '$1=[redacted]')
    $clean = [regex]::Replace($clean, '[\x00-\x1F\x7F]+', ' ').Trim()
    if ($clean.Length -gt $MaxLength) { $clean = $clean.Substring(0, $MaxLength) }
    return $clean
}

function Write-MspRunLog {
    <#
    .SYNOPSIS
        Appends one JSON line to the run log: one record per automation decision, with a fixed set of fields and no secrets.
    .DESCRIPTION
        The record holds the time (UTC), the run id, the function, the kind (alert, patch, onboarding, offboarding, inventory or rollback), the target (a device or user name), the action, the result
        (success, failure, ticketed, unchanged, skipped or refused), a reason and whether a ticket was opened or raised. Nothing else is ever written, and every text goes through ConvertTo-MspSafeText.
        With no path it does nothing, so a caller that was not given a log pays nothing.
    #>
    [CmdletBinding()]
    [OutputType([void])]
    param(
        [AllowNull()][AllowEmptyString()][string]$Path,
        [Parameter(Mandatory)][string]$RunId,
        [Parameter(Mandatory)][string]$FunctionName,
        [Parameter(Mandatory)][ValidateSet('alert', 'patch', 'onboarding', 'offboarding', 'inventory', 'rollback')][string]$Kind,
        [Parameter(Mandatory)][AllowEmptyString()][string]$Target,
        [Parameter(Mandatory)][string]$Action,
        [Parameter(Mandatory)][ValidateSet('success', 'failure', 'ticketed', 'unchanged', 'skipped', 'refused')][string]$Result,
        [AllowEmptyString()][string]$Reason = '',
        [bool]$Ticket = $false
    )
    if (-not $Path) { return }
    $record = [ordered]@{
        ts       = (Get-MspNow).ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'")
        run      = $RunId
        function = $FunctionName
        kind     = $Kind
        target   = ConvertTo-MspSafeText -Text $Target
        action   = ConvertTo-MspSafeText -Text $Action
        result   = $Result
        reason   = ConvertTo-MspSafeText -Text $Reason
        ticket   = $Ticket
    }
    $line = (ConvertTo-Json -InputObject $record -Compress) + "`n"
    $folder = Split-Path -Parent $Path
    if ($folder -and -not (Test-Path -LiteralPath $folder)) { $null = New-Item -ItemType Directory -Path $folder -Force }
    [System.IO.File]::AppendAllText($Path, $line, [System.Text.UTF8Encoding]::new($false))
}
