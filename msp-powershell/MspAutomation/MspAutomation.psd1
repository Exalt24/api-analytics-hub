@{
    RootModule            = 'MspAutomation.psm1'
    ModuleVersion         = '0.2.0'
    GUID                  = 'b6a9a0c4-5d0e-4f0e-9d49-7c0f5a1d2e31'
    Author                = 'Daniel Alexis Cruz'
    Description           = 'MSP automation helpers: NinjaOne, ConnectWise Manage and Microsoft Graph REST calls, an alert remediation runbook, patch orchestration with approval policy and maintenance windows, user onboarding and offboarding with a completion report and rollback, inventory drift between the RMM and the PSA, ticket auto-triage, and a run log with an automation report. Written from the vendors public documentation and tested against stand-in servers, never a live tenant.'
    PowerShellVersion     = '7.0'
    CompatiblePSEditions  = @('Core')
    FunctionsToExport     = @(
        'Connect-NinjaOne'
        'Get-NinjaAlert'
        'Connect-ConnectWise'
        'Get-ConnectWiseTicket'
        'New-ConnectWiseTicket'
        'Update-ConnectWiseTicket'
        'Add-ConnectWiseTicketNote'
        'Resolve-MspRemediationAction'
        'Invoke-MspAlertRemediation'
        'Invoke-MspWindowsAction'
        'Invoke-MspTicketTriage'
        'Connect-MspGraph'
        'Get-MspGraphUser'
        'Invoke-MspUserOnboarding'
        'Invoke-MspUserOffboarding'
        'Undo-MspUserOnboarding'
        'Undo-MspUserOffboarding'
        'Get-NinjaDevice'
        'Get-NinjaDevicePatch'
        'Set-NinjaDeviceMaintenance'
        'Clear-NinjaDeviceMaintenance'
        'Test-MspMaintenanceWindow'
        'Resolve-MspPatchDecision'
        'Invoke-MspPatchOrchestration'
        'Undo-MspPatchMaintenance'
        'Get-ConnectWiseConfiguration'
        'New-ConnectWiseConfiguration'
        'Update-ConnectWiseConfiguration'
        'Compare-MspInventory'
        'Undo-MspInventoryFix'
        'Get-MspAutomationReport'
        'Invoke-MspRansomwareTriage'
        'Get-MspInboxRuleFinding'
        'Set-MspInboxRuleEnabled'
    )
    CmdletsToExport       = @()
    VariablesToExport     = @()
    AliasesToExport       = @()
    PrivateData           = @{ PSData = @{ Tags = @('MSP', 'NinjaOne', 'ConnectWise', 'MicrosoftGraph', 'automation'); LicenseUri = 'https://github.com/Exalt24/api-analytics-hub/blob/main/LICENSE' } }
}
