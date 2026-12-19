# The inbox rule shapes the incident tests build mailboxes from: a Graph messageRule's actions and conditions, and the risk the audit must give each one. Read in discovery and in the run.
Set-StrictMode -Version Latest

function Get-RuleRecipient([string]$Address) { @{ emailAddress = @{ name = 'x'; address = $Address } } }

$script:templates = [ordered]@{
    'fwd-outside'      = @{ Risk = 'High';   Actions = @{ forwardTo = @(Get-RuleRecipient 'attacker@evil.example'); stopProcessingRules = $true } }
    'fwd-attach-out'   = @{ Risk = 'High';   Actions = @{ forwardAsAttachmentTo = @(Get-RuleRecipient 'x@gmail.example') } }
    'redirect-out'     = @{ Risk = 'High';   Actions = @{ redirectTo = @(Get-RuleRecipient 'drop@evil.example') } }
    'fwd-inside'       = @{ Risk = 'None';   Actions = @{ forwardTo = @(Get-RuleRecipient 'colleague@acme.example') } }
    'perm-delete'      = @{ Risk = 'High';   Actions = @{ permanentDelete = $true }; Conditions = @{ senderContains = @('vendor') } }
    'delete-invoice'   = @{ Risk = 'High';   Actions = @{ delete = $true }; Conditions = @{ subjectContains = @('Invoice', 'payment') } }
    'delete-all'       = @{ Risk = 'High';   Actions = @{ delete = $true } }
    'delete-lunch'     = @{ Risk = 'Medium'; Actions = @{ delete = $true }; Conditions = @{ subjectContains = @('lunch menu') } }
    'move-rss-all'     = @{ Risk = 'High';   Actions = @{ moveToFolder = 'F-RSS' } }
    'move-rss-lunch'   = @{ Risk = 'Medium'; Actions = @{ moveToFolder = 'F-RSS' }; Conditions = @{ subjectContains = @('lunch menu') } }
    'move-projects'    = @{ Risk = 'None';   Actions = @{ moveToFolder = 'F-PROJ' }; Conditions = @{ senderContains = @('boss') } }
    'move-unknown'     = @{ Risk = 'None';   Actions = @{ moveToFolder = 'F-GONE' } }
    'read-security'    = @{ Risk = 'High';   Actions = @{ markAsRead = $true }; Conditions = @{ bodyOrSubjectContains = @('Security alert') } }
    'read-newsletter'  = @{ Risk = 'Medium'; Actions = @{ markAsRead = $true }; Conditions = @{ senderContains = @('newsletter') } }
    'words-only'       = @{ Risk = 'Medium'; Actions = @{ assignCategories = @('Finance') }; Conditions = @{ subjectContains = @('wire transfer') } }
    'stop-only'        = @{ Risk = 'Low';    Actions = @{ stopProcessingRules = $true } }
    'plain-category'   = @{ Risk = 'None';   Actions = @{ assignCategories = @('Team') }; Conditions = @{ senderContains = @('standup') } }
}
