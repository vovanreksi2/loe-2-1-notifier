// Інфраструктура бота LOE 2.1: Azure Functions (Flex Consumption) + storage + Application Insights.
// Розгортається воркфлоу .github/workflows/deploy.yml у наперед створену групу ресурсів.
//
// Без ключів доступу: функція ходить у storage через system-assigned managed identity
// (AzureWebJobsStorage__accountName), спільний ключ storage вимкнено.

@description('Регіон. За замовчуванням — регіон групи ресурсів.')
param location string = resourceGroup().location

@description('Префікс імен ресурсів.')
@minLength(3)
@maxLength(12)
param baseName string = 'loe21'

@description('Як часто перевіряти графік (NCRONTAB із секундами). Кожну хвилину: 0 * * * * *')
param checkSchedule string = '0 */5 * * * *'

@secure()
@description('Токен бота від @BotFather.')
param telegramBotToken string

@secure()
@description('chat_id, куди слати сповіщення.')
param telegramChatId string

@secure()
@description('Секрет webhook Telegram (secret_token у setWebhook): A-Z, a-z, 0-9, _ і -. Порожній — /status вимкнено.')
param telegramWebhookSecret string = ''

var suffix = uniqueString(resourceGroup().id)
var functionAppName = '${baseName}-func-${suffix}'
var storageName = toLower(take('${baseName}st${suffix}', 24))
var deploymentContainer = 'deployments'
var stateContainer = 'loe-state' // має збігатися з STATE_BLOB у function_app.py

// Storage Blob Data Owner: хост функцій (локи таймера), пакет розгортання і стан бота
var blobDataOwnerRoleId = 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource deployments 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: deploymentContainer
}

resource state 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: stateContainer
}

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${baseName}-logs-${suffix}'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: 1 } // запобіжник: бот пише кілька МБ на добу
  }
}

resource insights 'Microsoft.Insights/components@2020-02-02' = {
  name: '${baseName}-ai-${suffix}'
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logs.id
  }
}

resource plan 'Microsoft.Web/serverfarms@2024-04-01' = {
  name: '${baseName}-plan-${suffix}'
  location: location
  kind: 'functionapp'
  sku: {
    name: 'FC1'
    tier: 'FlexConsumption'
  }
  properties: {
    reserved: true // Linux
  }
}

resource functionApp 'Microsoft.Web/sites@2024-04-01' = {
  name: functionAppName
  location: location
  kind: 'functionapp,linux'
  identity: { type: 'SystemAssigned' }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${storage.properties.primaryEndpoints.blob}${deploymentContainer}'
          authentication: { type: 'SystemAssignedIdentity' }
        }
      }
      scaleAndConcurrency: {
        maximumInstanceCount: 40 // таймер однаково синглтон; менше значення Flex не приймає
        instanceMemoryMB: 512 // найменший розмір — найдешевше в GB-s
      }
      runtime: {
        name: 'python'
        version: '3.12'
      }
    }
    siteConfig: {
      minTlsVersion: '1.2'
      appSettings: [
        { name: 'AzureWebJobsStorage__accountName', value: storage.name }
        { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: insights.properties.ConnectionString }
        { name: 'TELEGRAM_BOT_TOKEN', value: telegramBotToken }
        { name: 'TELEGRAM_CHAT_ID', value: telegramChatId }
        { name: 'TELEGRAM_WEBHOOK_SECRET', value: telegramWebhookSecret }
        { name: 'CHECK_SCHEDULE', value: checkSchedule }
      ]
    }
  }
  dependsOn: [deployments, state]
}

resource blobOwner 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, functionApp.id, blobDataOwnerRoleId)
  scope: storage
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobDataOwnerRoleId)
    principalId: functionApp.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

output functionAppName string = functionApp.name
output functionAppHost string = functionApp.properties.defaultHostName
output storageAccountName string = storage.name
