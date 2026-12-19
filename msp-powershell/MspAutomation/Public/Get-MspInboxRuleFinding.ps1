function Get-MspInboxRuleFinding {
    <#
    .SYNOPSIS
        Reads a mailbox's inbox rules through Microsoft Graph and reports the ones a compromised account usually carries: a forward to an outside address, a delete or a move to a hidden folder, a mark as read on a security or payment word.
    .DESCRIPTION
        Reads GET /users/{id}/mailFolders/inbox/messageRules (every page), and for a rule that moves mail reads the destination folder's display name (GET /users/{id}/mailFolders/{id}), then judges each rule
        (Resolve-MspInboxRuleRisk): High, Medium, Low or None, with the reasons and the outside addresses it forwards to. It changes nothing. A rule the owner cannot see in Outlook (hasError, isReadOnly) is reported as it is.
        Read it next to the sign in log: a High rule created in the same minutes as an unusual sign in is the usual shape of a business email compromise. The way to switch one off is Set-MspInboxRuleEnabled.
    .PARAMETER Session
        A session from Connect-MspGraph.
    .PARAMETER UserPrincipalName
        The mailbox owner's principal name or id.
    .PARAMETER InternalDomain
        The company's own mail domains. A forward to any other domain counts as outside; with none given every forward counts as outside.
    .EXAMPLE
        Get-MspInboxRuleFinding -Session $graph -UserPrincipalName 'ada@acme.example' -InternalDomain 'acme.example'
    .OUTPUTS
        One result: UserPrincipalName, RulesRead, Verdict (Suspicious when any rule is High, Review when the worst is Medium, otherwise Clear), Rules (every rule judged) and High (the High ones).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidatePattern('^[^/\\?#\s]+$')][string]$UserPrincipalName,
        [string[]]$InternalDomain = @()
    )
    $key = [uri]::EscapeDataString($UserPrincipalName)
    $rules = @(Get-MspGraphCollection -Session $Session -Path "/users/$key/mailFolders/inbox/messageRules")
    $folderNames = @{}
    foreach ($rule in $rules) {
        $folderId = [string](Get-MspProperty -InputObject (Get-MspProperty -InputObject $rule -Name 'actions' -Default $null) -Name 'moveToFolder' -Default '')
        if ($folderId -and -not $folderNames.ContainsKey($folderId)) {
            $response = Invoke-MspGraphRequest -Session $Session -Method GET -Path "/users/$key/mailFolders/$([uri]::EscapeDataString($folderId))" -Query @{ '$select' = 'id,displayName' }
            $folderNames[$folderId] = if ($response.StatusCode -eq 200) { [string](Get-MspProperty -InputObject (ConvertFrom-MspJson -Content $response.Content -What 'Graph') -Name 'displayName' -Default '') } else { '' }
        }
    }
    $judged = @($rules | ForEach-Object { Resolve-MspInboxRuleRisk -Rule $_ -InternalDomain $InternalDomain -FolderNames $folderNames })
    $high = @($judged | Where-Object Risk -EQ 'High')
    $verdict = if ($high.Count -gt 0) { 'Suspicious' } elseif (@($judged | Where-Object Risk -EQ 'Medium').Count -gt 0) { 'Review' } else { 'Clear' }
    [pscustomobject]@{
        PSTypeName        = 'MspAutomation.InboxRuleReport'
        UserPrincipalName = $UserPrincipalName
        RulesRead         = $rules.Count
        Verdict           = $verdict
        Rules             = $judged
        High              = $high
    }
}
