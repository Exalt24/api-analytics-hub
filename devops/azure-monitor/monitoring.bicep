// Azure Monitor, Application Insights and a Cost Management budget for the analytics hub API, as code.
// Written from Microsoft's published resource reference and validated with the Bicep compiler (`bicep build`).
// It has NOT been deployed: no Azure subscription is held. What the compiler does and does not check:
// docs/test-runs/2026-12-17-azure-monitor-bicep-compile.txt.
targetScope = 'resourceGroup'

@description('Where the monitoring resources live.')
param location string = resourceGroup().location

@description('Base name for every resource.')
param baseName string = 'analyticshub'

@description('Public health URL of the API that the availability test calls.')
param healthUrl string = 'https://analytics-hub-api.example.invalid/health'

@description('Who is told when an alert fires.')
param alertEmail string = 'oncall@example.invalid'

@description('Monthly spend limit for this resource group, in the billing currency.')
param monthlyBudget int = 50

@description('First day of the budget month (must be the first of a month).')
param budgetStart string = '2027-01-01'

var tags = { purpose: 'monitoring', managedBy: 'bicep' }

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${baseName}-logs'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource insights 'Microsoft.Insights/components@2020-02-02' = {
  name: '${baseName}-insights'
  location: location
  kind: 'web'
  tags: tags
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logs.id
  }
}

resource onCall 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: '${baseName}-oncall'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'oncall'
    enabled: true
    emailReceivers: [
      {
        name: 'oncall-email'
        emailAddress: alertEmail
        useCommonAlertSchema: true
      }
    ]
  }
}

// An availability test: a standard test that calls /health every five minutes from three places.
resource healthTest 'Microsoft.Insights/webtests@2022-06-15' = {
  name: '${baseName}-health'
  location: location
  kind: 'standard'
  tags: union(tags, { 'hidden-link:${insights.id}': 'Resource' })
  properties: {
    SyntheticMonitorId: '${baseName}-health'
    Name: 'API health'
    Enabled: true
    Frequency: 300
    Timeout: 30
    Kind: 'standard'
    RetryEnabled: true
    Locations: [
      { Id: 'apac-sg-sin-azr' }
      { Id: 'emea-nl-ams-azr' }
      { Id: 'us-va-ash-azr' }
    ]
    Request: {
      RequestUrl: healthUrl
      HttpVerb: 'GET'
      ParseDependentRequests: false
    }
    ValidationRules: {
      ExpectedHttpStatusCode: 200
      SSLCheck: true
      SSLCertRemainingLifetimeCheck: 7
    }
  }
}

// Fires when fewer than 90 percent of the availability checks passed over ten minutes.
resource availabilityAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: '${baseName}-availability-low'
  location: 'global'
  tags: tags
  properties: {
    description: 'The health endpoint failed too many availability checks.'
    severity: 1
    enabled: true
    scopes: [ insights.id ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT10M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          name: 'availability'
          metricName: 'availabilityResults/availabilityPercentage'
          metricNamespace: 'microsoft.insights/components'
          operator: 'LessThan'
          threshold: 90
          timeAggregation: 'Average'
          criterionType: 'StaticThresholdCriterion'
        }
      ]
    }
    actions: [ { actionGroupId: onCall.id } ]
  }
  dependsOn: [ healthTest ]
}

// Cost Management: tell the same people at 80 percent of the budget and again when 100 percent is forecast.
resource budget 'Microsoft.Consumption/budgets@2023-05-01' = {
  name: '${baseName}-monthly'
  properties: {
    category: 'Cost'
    amount: monthlyBudget
    timeGrain: 'Monthly'
    timePeriod: { startDate: budgetStart }
    notifications: {
      actual80: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: [ alertEmail ]
      }
      forecast100: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 100
        thresholdType: 'Forecasted'
        contactEmails: [ alertEmail ]
      }
    }
  }
}

output insightsName string = insights.name
output alertName string = availabilityAlert.name
