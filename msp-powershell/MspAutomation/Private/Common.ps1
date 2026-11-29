function Wait-MspInterval {
    <#
    .SYNOPSIS
        Waits. The one place the module sleeps, so a test can replace it and record how long a retry or a verification would have waited.
    #>
    [CmdletBinding()]
    [OutputType([void])]
    param(
        [Parameter(Mandatory)][ValidateRange(0, 3600)][double]$Seconds
    )
    if ($Seconds -gt 0) {
        Start-Sleep -Milliseconds ([int][math]::Ceiling($Seconds * 1000))
    }
}

function Get-MspProperty {
    <#
    .SYNOPSIS
        Reads a property of a parsed JSON object, or the default when it is absent or null. Strict mode makes a plain read of a missing property an error.
    #>
    [CmdletBinding()]
    [OutputType([object])]
    param(
        [Parameter(Mandatory)][AllowNull()][object]$InputObject,
        [Parameter(Mandatory)][AllowEmptyString()][string]$Name,
        [object]$Default = $null
    )
    if ($null -eq $InputObject -or $Name -eq '') { return $Default }
    if ($InputObject -is [System.Collections.IDictionary]) {
        if ($InputObject.Contains($Name) -and $null -ne $InputObject[$Name]) { return $InputObject[$Name] }
        return $Default
    }
    $property = $InputObject.PSObject.Properties[$Name]
    if ($null -eq $property -or $null -eq $property.Value) { return $Default }
    return $property.Value
}

function Assert-MspBaseUrl {
    <#
    .SYNOPSIS
        Returns an API address as scheme, host and path with no trailing slash, or throws. Only https, or http to a loopback stand-in; no user name, query or fragment.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][uri]$Url,
        [Parameter(Mandatory)][string]$What,
        [switch]$AllowPath
    )
    if (-not $Url.IsAbsoluteUri) { throw [System.ArgumentException]::new("$What must be an absolute address.") }
    $loopback = $Url.Host -in @('127.0.0.1', 'localhost')
    if ($Url.UserInfo -or $Url.Query -or $Url.Fragment) { throw [System.ArgumentException]::new("$What must be a plain address.") }
    if ($Url.Scheme -ne 'https' -and -not ($loopback -and $Url.Scheme -eq 'http')) { throw [System.ArgumentException]::new("$What must use https.") }
    $path = $Url.AbsolutePath.TrimEnd('/')
    if (-not $AllowPath -and $path) { throw [System.ArgumentException]::new("$What must be a bare address with no path.") }
    if ($path.Contains('..') -or $path.Contains('//')) { throw [System.ArgumentException]::new("$What has a path that is not plain.") }
    return '{0}://{1}{2}' -f $Url.Scheme, $Url.Authority, $path
}

function Get-MspHeaderValue {
    <#
    .SYNOPSIS
        One response header as a single string, or $null. A missing key in a header dictionary throws, so every read goes through here.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][AllowNull()][object]$Headers,
        [Parameter(Mandatory)][string]$Name
    )
    if ($null -eq $Headers) { return $null }
    foreach ($key in $Headers.Keys) {
        if ($key -ieq $Name) { return (@($Headers[$key]) -join ', ') }
    }
    return $null
}

function Get-MspRetryWait {
    <#
    .SYNOPSIS
        How long to wait before the next try: the Retry-After the server sent (seconds, or an HTTP date), else a doubling delay from the base.
    #>
    [CmdletBinding()]
    [OutputType([double])]
    param(
        [AllowNull()][string]$RetryAfter,
        [Parameter(Mandatory)][ValidateRange(1, 20)][int]$Attempt,
        [Parameter(Mandatory)][double]$BaseDelaySeconds
    )
    if ($RetryAfter) {
        $seconds = 0.0
        if ([double]::TryParse($RetryAfter.Trim(), [System.Globalization.NumberStyles]::Float, [cultureinfo]::InvariantCulture, [ref]$seconds) -and $seconds -ge 0) { return $seconds }
        $date = [datetimeoffset]::MinValue
        if ([datetimeoffset]::TryParse($RetryAfter.Trim(), [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal, [ref]$date)) {
            return [math]::Max(0.0, ($date - [datetimeoffset]::UtcNow).TotalSeconds)
        }
    }
    return $BaseDelaySeconds * [math]::Pow(2, $Attempt - 1)
}

function Invoke-MspHttp {
    <#
    .SYNOPSIS
        One HTTP call with a bounded retry on 429 and 5xx (and on a dropped connection). Returns StatusCode, Headers and Content for any other answer, including a 4xx, which the caller reads.
    .DESCRIPTION
        A 429, 500, 502, 503 or 504 is tried again up to MaxAttempts times in all. The wait is the server's Retry-After when it sent one, else BaseDelaySeconds doubling. A wait longer than
        MaxWaitSeconds is not slept: the call throws instead, so a long penalty is handed back to the caller and a script never sits for an hour. The error text carries the status and
        the name of the API only; a header, a body and a token are never put in a message.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][ValidateSet('GET', 'POST', 'PATCH', 'PUT', 'DELETE')][string]$Method,
        [Parameter(Mandatory)][uri]$Uri,
        [hashtable]$Headers = @{},
        [AllowNull()][object]$Body = $null,
        [string]$ContentType,
        [ValidateRange(1, 10)][int]$MaxAttempts = 4,
        [ValidateRange(1, 600)][int]$MaxWaitSeconds = 60,
        [ValidateRange(0, 60)][double]$BaseDelaySeconds = 1,
        [Parameter(Mandatory)][string]$What
    )
    $retryable = 429, 500, 502, 503, 504
    for ($attempt = 1; $true; $attempt++) {
        $response = $null
        $failure = $null
        $params = @{ Method = $Method; Uri = $Uri; Headers = $Headers; SkipHttpErrorCheck = $true; TimeoutSec = 30 }
        if ($null -ne $Body) { $params.Body = $Body }
        if ($ContentType) { $params.ContentType = $ContentType }
        try {
            $response = Invoke-WebRequest @params
        }
        catch [System.Net.Http.HttpRequestException], [System.IO.IOException], [System.Threading.Tasks.TaskCanceledException] {
            $failure = 'the connection failed'
        }
        if ($null -ne $response -and [int]$response.StatusCode -notin $retryable) {
            return [pscustomobject]@{ StatusCode = [int]$response.StatusCode; Headers = $response.Headers; Content = [string]$response.Content }
        }
        $reason = if ($failure) { $failure } else { "it answered $([int]$response.StatusCode)" }
        if ($attempt -ge $MaxAttempts) { throw "$What still failed after $MaxAttempts attempts: $reason." }
        $retryAfter = if ($null -ne $response) { Get-MspHeaderValue -Headers $response.Headers -Name 'Retry-After' } else { $null }
        $wait = Get-MspRetryWait -RetryAfter $retryAfter -Attempt $attempt -BaseDelaySeconds $BaseDelaySeconds
        if ($wait -gt $MaxWaitSeconds) { throw "$What asks to wait $([math]::Ceiling($wait)) seconds, more than the $MaxWaitSeconds second cap; try again later." }
        Wait-MspInterval -Seconds $wait
    }
}

function ConvertFrom-MspJson {
    <#
    .SYNOPSIS
        Parses a JSON answer, or throws a message that names the API and quotes none of the body.
    #>
    [CmdletBinding()]
    [OutputType([object])]
    param(
        [Parameter(Mandatory)][AllowEmptyString()][string]$Content,
        [Parameter(Mandatory)][string]$What
    )
    try {
        return ConvertFrom-Json -InputObject $Content -Depth 32 -NoEnumerate
    }
    catch {
        throw "$What answered with a body that is not JSON."
    }
}

function Get-MspRuleSet {
    <#
    .SYNOPSIS
        Loads and checks one of the module's rules files (remediation or triage). A malformed table throws, so a bad edit is found when it loads, not when an alert arrives.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][ValidateSet('remediation', 'triage')][string]$Name,
        [string]$Path
    )
    if (-not $Path) { $Path = Join-Path $script:MspModuleRoot "data/${Name}_rules.json" }
    $rules = ConvertFrom-MspJson -Content (Get-Content -LiteralPath $Path -Raw -Encoding utf8) -What "The $Name rules file"

    $levels = @($rules.priorityLevels)
    if ($levels.Count -eq 0) { throw "The $Name rules file has no priorityLevels." }
    for ($i = 0; $i -lt $levels.Count; $i++) {
        if ([int]$levels[$i].level -ne $i + 1) { throw "The $Name rules file priorityLevels must be numbered 1, 2, 3 in order." }
    }
    if (@($levels.id | Select-Object -Unique).Count -ne $levels.Count) { throw "The $Name rules file priorityLevels hold the same id twice." }

    if ($Name -eq 'remediation') {
        $known = 'clear-temp-files', 'restart-service', 'reset-dns', 'resync-time', 'reboot'
        $ids = @($rules.rules.id)
        if (@($ids | Select-Object -Unique).Count -ne $ids.Count) { throw 'The remediation rules file holds a rule id twice.' }
        foreach ($rule in @($rules.rules)) {
            if ($rule.action -notin $known) { throw "The remediation rule '$($rule.id)' names an action the module does not have: $($rule.action)." }
            if ($rule.risk -notin 'low', 'high') { throw "The remediation rule '$($rule.id)' has a risk that is neither low nor high." }
            if (@($rule.sourceTypes).Count -eq 0) { throw "The remediation rule '$($rule.id)' has no sourceTypes." }
        }
        foreach ($severity in $rules.severityLevel.PSObject.Properties) {
            if ([int]$severity.Value -lt 1 -or [int]$severity.Value -gt $levels.Count) { throw "The severity $($severity.Name) maps to a level that does not exist." }
        }
        if ([int]$rules.defaultLevel -lt 1 -or [int]$rules.defaultLevel -gt $levels.Count) { throw 'defaultLevel is not a level.' }
    }
    else {
        $names = @($rules.categories.name)
        if (@($names | Select-Object -Unique).Count -ne $names.Count) { throw 'The triage rules file holds a category twice.' }
        foreach ($category in @($rules.categories) + @($rules.fallbackCategory)) {
            if ([int]$category.basePriority -lt 1 -or [int]$category.basePriority -gt $levels.Count) { throw "The category '$($category.name)' has a base priority that is not a level." }
            if (-not $category.route) { throw "The category '$($category.name)' has no route." }
        }
        foreach ($tier in $rules.clientTiers.PSObject.Properties) {
            if ($null -eq $rules.tierShift.PSObject.Properties[[string]$tier.Value]) { throw "The client '$($tier.Name)' has a tier with no shift: $($tier.Value)." }
        }
        if ($null -eq $rules.tierShift.PSObject.Properties[[string]$rules.defaultTier]) { throw 'defaultTier has no shift.' }
    }
    return $rules
}

function Get-MspWordList {
    <#
    .SYNOPSIS
        The words of a text: lower case runs of letters and digits, in order.
    #>
    [CmdletBinding()]
    [OutputType([string[]])]
    param(
        [AllowNull()][AllowEmptyString()][string]$Text
    )
    $words = [string[]]@()
    if ($Text) { $words = [string[]]@([regex]::Matches($Text.ToLowerInvariant(), '[a-z0-9]+') | ForEach-Object { $_.Value }) }
    Write-Output -InputObject $words -NoEnumerate
}

function Test-MspPhrase {
    <#
    .SYNOPSIS
        True when the words of a phrase appear next to each other, in order, in the words of a text.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [Parameter(Mandatory)][AllowEmptyCollection()][string[]]$TextWords,
        [Parameter(Mandatory)][string]$Phrase
    )
    $needle = Get-MspWordList -Text $Phrase
    if ($needle.Count -eq 0) { return $false }
    $haystack = $TextWords -join ' '
    return (' ' + $haystack + ' ').Contains(' ' + ($needle -join ' ') + ' ')
}
