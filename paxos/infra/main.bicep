// Stage 8: Azure side of the backup. Backup storage, Function app for
// snapshot events, and an Event Grid subscription that delivers BlobCreated events.
//
// Deploy in two steps (the subscription needs the function code to exist):
//   1. az deployment group create -g <rg> -f infra/main.bicep
//   2. zip-deploy functions/ to the function app
//   3. az deployment group create -g <rg> -f infra/main.bicep -p deploySubscription=true

@description('Short prefix for resource names: lowercase letters and digits, max 8 characters')
param prefix string = 'raftbkp'

param location string = resourceGroup().location

@description('Create the Event Grid subscription. Set true only after the function code is deployed.')
param deploySubscription bool = false

var suffix = uniqueString(resourceGroup().id)
var backupAccountName = toLower('${prefix}${suffix}')          // 7 + 13 = 20 chars
var functionStorageName = toLower('${prefix}fn${suffix}')      // 9 + 13 = 22 chars

// Snapshots and manifest live here.
resource backup 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: backupAccountName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
  }
}

resource backupBlobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: backup
  name: 'default'
}

resource backupContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: backupBlobs
  name: 'backups'
  properties: { publicAccess: 'None' }
}

// Functions runtime needs its own storage account. Not the backup data.
resource functionStorage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: functionStorageName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
  }
}

resource plan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: '${prefix}-plan'
  location: location
  sku: { name: 'Y1', tier: 'Dynamic' }   // consumption: no cost while idle
  kind: 'functionapp'
  properties: { reserved: true }         // Linux
}

resource func 'Microsoft.Web/sites@2023-12-01' = {
  name: '${prefix}-func-${suffix}'
  location: location
  kind: 'functionapp,linux'
  identity: { type: 'SystemAssigned' }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    siteConfig: {
      linuxFxVersion: 'Python|3.11'
      minTlsVersion: '1.2'
      appSettings: [
        {
          name: 'AzureWebJobsStorage'
          value: 'DefaultEndpointsProtocol=https;AccountName=${functionStorage.name};AccountKey=${functionStorage.listKeys().keys[0].value};EndpointSuffix=${environment().suffixes.storage}'
        }
        { name: 'FUNCTIONS_EXTENSION_VERSION', value: '~4' }
        { name: 'FUNCTIONS_WORKER_RUNTIME', value: 'python' }
      ]
    }
  }
}

// Event Grid reads BlobCreated events from the backup account.
resource topic 'Microsoft.EventGrid/systemTopics@2024-06-01-preview' = {
  name: '${prefix}-topic'
  location: location
  properties: {
    source: backup.id
    topicType: 'Microsoft.Storage.StorageAccounts'
  }
}

resource subscription 'Microsoft.EventGrid/systemTopics/eventSubscriptions@2024-06-01-preview' = if (deploySubscription) {
  parent: topic
  name: 'on-backup'
  properties: {
    destination: {
      endpointType: 'AzureFunction'
      properties: {
        resourceId: '${func.id}/functions/on_backup'
      }
    }
    filter: {
      includedEventTypes: [ 'Microsoft.Storage.BlobCreated' ]
      subjectBeginsWith: '/blobServices/default/containers/backups/blobs/snapshot-'
    }
  }
}

output backupAccountName string = backup.name
output functionAppName string = func.name
