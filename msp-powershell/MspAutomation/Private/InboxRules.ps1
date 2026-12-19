function Get-MspRuleRecipientAddress {
    <#
    .SYNOPSIS
        The lower case addresses of a messageRule recipient list (forwardTo, forwardAsAttachmentTo, redirectTo), each recipient being { emailAddress: { name, address } }.
    #>
    [CmdletBinding()]
    [OutputType([System.Object[]])]
    param([AllowNull()][object]$Recipients)
    $out = foreach ($r in @($Recipients)) {
        $address = [string](Get-MspProperty -InputObject (Get-MspProperty -InputObject $r -Name 'emailAddress' -Default $null) -Name 'address' -Default '')
        if ($address) { $address.Trim().ToLowerInvariant() }
    }
    return @($out)
}

function Get-MspRuleConditionText {
    <#
    .SYNOPSIS
        Every word a messageRule condition looks for (subject, body, sender and header text), lower case, in one list.
    #>
    [CmdletBinding()]
    [OutputType([string[]])]
    param([AllowNull()][object]$Conditions)
    $words = [System.Collections.Generic.List[string]]::new()
    foreach ($name in 'subjectContains', 'bodyContains', 'bodyOrSubjectContains', 'senderContains', 'headerContains') {
        foreach ($w in @(Get-MspProperty -InputObject $Conditions -Name $name -Default @())) { $words.Add(([string]$w).ToLowerInvariant()) }
    }
    return $words.ToArray()
}

function Resolve-MspInboxRuleRisk {
    <#
    .SYNOPSIS
        Judges one messageRule: what it forwards outside the company, what it deletes or hides, and whether it is aimed at the words an attacker hides from the owner (invoice, payment, password, security alert).
    .DESCRIPTION
        High: a forward, forward as attachment or redirect to an address outside -InternalDomain; a permanent delete; a delete or a move to a hidden folder (Deleted Items, RSS Feeds, RSS Subscriptions,
        Archive, Conversation History, Junk Email) that has no condition at all or whose condition names a security or payment word; mark as read on such a word. Medium: a delete, a move to a hidden folder or
        a mark as read with a condition that names no such word, and a security or payment word condition with no hiding action. Low: stop processing more rules on its own. None otherwise.
        FolderNames maps a folder id to its display name, read by the caller.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Rule,
        [string[]]$InternalDomain = @(),
        [hashtable]$FolderNames = @{}
    )
    $hiddenFolders = @('deleted items', 'rss feeds', 'rss subscriptions', 'archive', 'conversation history', 'junk email')
    $words = @('invoice', 'payment', 'wire', 'password', 'security', 'mfa', 'verification', 'verify', 'sign-in', 'alert', 'bank', 'payroll')
    $actions = Get-MspProperty -InputObject $Rule -Name 'actions' -Default $null
    $conditions = Get-MspProperty -InputObject $Rule -Name 'conditions' -Default $null
    $internal = @($InternalDomain | ForEach-Object { $_.Trim().TrimStart('@').ToLowerInvariant() })
    $reasons = [System.Collections.Generic.List[string]]::new()
    $high = $false
    $medium = $false

    $targets = [System.Collections.Generic.List[string]]::new()
    foreach ($kind in 'forwardTo', 'forwardAsAttachmentTo', 'redirectTo') {
        foreach ($address in (Get-MspRuleRecipientAddress -Recipients (Get-MspProperty -InputObject $actions -Name $kind -Default @()))) {
            $domain = $address.Substring($address.LastIndexOf('@') + 1)
            if ($internal -notcontains $domain) { $targets.Add($address); $reasons.Add("$kind-outside:$address"); $high = $true }
        }
    }
    $conditionWords = @(Get-MspRuleConditionText -Conditions $conditions)
    $hasCondition = ($null -ne $conditions) -and (@($conditions.PSObject.Properties | Where-Object { $null -ne $_.Value -and @($_.Value).Count -gt 0 }).Count -gt 0)
    $sensitive = @($conditionWords | Where-Object { $w = $_; @($words | Where-Object { $w.Contains($_) }).Count -gt 0 }).Count -gt 0

    $hides = $false
    if ([bool](Get-MspProperty -InputObject $actions -Name 'permanentDelete' -Default $false)) { $reasons.Add('permanent-delete'); $high = $true; $hides = $true }
    if ([bool](Get-MspProperty -InputObject $actions -Name 'delete' -Default $false)) {
        $hides = $true
        if (-not $hasCondition) { $reasons.Add('delete-all-mail'); $high = $true }
        elseif ($sensitive) { $reasons.Add('delete-sensitive-words'); $high = $true }
        else { $reasons.Add('delete'); $medium = $true }
    }
    $folderId = [string](Get-MspProperty -InputObject $actions -Name 'moveToFolder' -Default '')
    if ($folderId) {
        $folderName = ([string]$FolderNames[$folderId]).ToLowerInvariant()
        if ($folderName -and $hiddenFolders -contains $folderName) {
            $hides = $true
            $reasons.Add("move-to-hidden-folder:$folderName")
            if (-not $hasCondition -or $sensitive) { $high = $true } else { $medium = $true }
        }
    }
    if ([bool](Get-MspProperty -InputObject $actions -Name 'markAsRead' -Default $false)) {
        if ($sensitive) { $reasons.Add('mark-read-sensitive-words'); $high = $true; $hides = $true }
        elseif ($hasCondition) { $reasons.Add('mark-read'); $medium = $true }
    }
    if ($sensitive -and -not $hides -and -not $high) { $reasons.Add('sensitive-words-no-hiding-action'); $medium = $true }
    if ([bool](Get-MspProperty -InputObject $actions -Name 'stopProcessingRules' -Default $false) -and $reasons.Count -eq 0) { $reasons.Add('stop-processing-rules') }

    $risk = if ($high) { 'High' } elseif ($medium) { 'Medium' } elseif ($reasons.Count -gt 0) { 'Low' } else { 'None' }
    [pscustomobject]@{
        PSTypeName     = 'MspAutomation.InboxRuleFinding'
        RuleId         = [string](Get-MspProperty -InputObject $Rule -Name 'id' -Default '')
        Name           = [string](Get-MspProperty -InputObject $Rule -Name 'displayName' -Default '')
        Enabled        = [bool](Get-MspProperty -InputObject $Rule -Name 'isEnabled' -Default $false)
        Risk           = $risk
        Reasons        = $reasons.ToArray()
        ForwardTargets = $targets.ToArray()
    }
}
