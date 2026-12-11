# Prácticas hands-on de monitorización y logging en Azure y Google Cloud

**Máster en Cloud Computing e IA · Diciembre de 2026**

Una VM sigue enviando señales de vida, pero su página web ha dejado de cargar. Una API devuelve HTTP 200, pero el producto que pide el cliente no existe. En esta sesión investigarás ambos casos y construirás un panel que otra persona pueda usar para verificar tu diagnóstico.

## 0. Objetivos y preparación

**Antes de empezar**

- En Azure necesitas una suscripción de laboratorio, una región con cuota para una VM Ubuntu de 2 vCPU y permisos para crear recursos de cómputo, red y monitorización, asociar reglas de recopilación y usar Network Watcher. Usa un grupo de recursos exclusivo.
- En Google Cloud utiliza un proyecto de prácticas con facturación. Necesitarás habilitar APIs, desplegar desde código fuente, invocar Cloud Run, administrar las cuentas de laboratorio, crear una VM con su red y configurar métricas, alertas y canales.

En **Azure Cloud Shell** comprueba la suscripción. Sustituye el identificador si necesitas cambiarla. La práctica usa **East US** (`eastus`). Antes de crear el grupo, comprueba la cuota: necesitas al menos 2 vCPU libres (límite menos uso) en **Total Regional vCPUs** y en la familia del tamaño que vas a usar. Si se reinicia la sesión, vuelve a ejecutar las variables.

```bash
az account list -o table
az account set --subscription "ID_DE_TU_SUSCRIPCION"
az account show --query '{suscripcion:name,id:id}' -o table
export RG=rg-monitor-aula
export LOCATION=eastus
az vm list-usage --location "$LOCATION" \
  --query "[?name.value=='cores' || name.value=='standardBSFamily' || name.value=='standardDSv5Family'].{Cuota:localName,Usado:currentValue,Limite:limit}" -o table
az group create --name "$RG" --location "$LOCATION" -o table

az group list --query "[].{Nombre:name,Region:location,Estado:properties.provisioningState}" -o table
```

En **Google Cloud Shell**, localiza tu proyecto. Si el proyecto activo no es el de prácticas o sale vacío, ejecuta `export PROJECT_ID="ID_DE_TU_PROYECTO"` con el ID de la lista y continúa. La práctica usa **us-central1 (Iowa)**. Si cambias de región, elige una zona de esa misma región. Si se reinicia la sesión, vuelve a ejecutar las variables de este bloque.

```bash
gcloud projects list --format='table(projectId,name,projectNumber)'
export PROJECT_ID=$(gcloud config get-value project 2>/dev/null)
echo "Proyecto activo: ${PROJECT_ID:-NINGUNO}"
export REGION=us-central1
export ZONE=us-central1-a
export SERVICE=inventario-monitor
gcloud config set project "$PROJECT_ID"
gcloud auth list --filter=status:ACTIVE --format='value(account)'
gcloud projects describe "$PROJECT_ID" --format='table(projectId,projectNumber)'
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com compute.googleapis.com iam.googleapis.com \
  logging.googleapis.com monitoring.googleapis.com cloudresourcemanager.googleapis.com
gcloud compute regions describe "$REGION" --flatten=quotas \
  --format="table(quotas.metric:label=Cuota,quotas.usage:label=Usado,quotas.limit:label=Limite)" \
  | grep -E '^(CUOTA|CPUS|IN_USE_ADDRESSES) '

```

## 1. Azure Monitor · Una VM bajo carga y una web inaccesible

En esta sección configurarás todo desde **Azure Cloud Shell (Bash)** con las variables del bloque 0. El portal se usa para ver resultados y para construir el workbook. Si se reinicia Cloud Shell, vuelve a ejecutar las variables del bloque 0 y el bloque **Variables de la VM** de 1.1.

### 1.1. Desplegar Nginx y establecer una referencia

1. Define los nombres de la práctica e indica la **IPv4 pública de tu puesto**. Cloud Shell no puede averiguarla, porque sale a Internet con otra IP. Consúltala en el puesto, por ejemplo en PowerShell con `Invoke-RestMethod https://api.ipify.org`.

```bash
export VM=vm-monitor
export VM_SIZE=Standard_D2s_v4
export ADMIN_USER=azureuser
export IP_PUESTO="TU_IPV4_PUBLICA"
export IP_PUESTO=$(printf '%s' "$IP_PUESTO" | tr -d '[:space:]')
[[ "$IP_PUESTO" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] && echo "IP del puesto: [$IP_PUESTO]" || echo "IP_PUESTO no es una IPv4 válida: [$IP_PUESTO]"
mkdir -p ~/monitor-aula && cd ~/monitor-aula
```

2. Comprueba la cuota antes de crear la VM. Toda VM debe caber a la vez en el total regional de vCPU (`cores`) y en la cuota de la familia de su tamaño. `Standard_D2s_v4` pertenece a `standardDSv4Family`. Necesitas al menos 2 vCPU libres (límite menos uso) en ambas líneas. La CLI devuelve `limit` como texto, por eso la consulta usa `to_number()`.

```bash
az vm list-usage --location "$LOCATION" \
  --query "[?name.value=='cores' || name.value=='standardDSv4Family'].{Cuota:name.value,Usado:currentValue,Limite:limit}" -o table
```

Si la familia no tiene cuota, esta consulta lista las que tienen al menos 2 vCPU de límite:

```bash
az vm list-usage --location "$LOCATION" \
  --query "[?contains(name.value,'Family') && to_number(limit) >= \`2\`].{Familia:name.value,Usado:currentValue,Limite:limit}" -o table
```

3. Crea la VM. Cada opción corresponde a una decisión del asistente del portal: imagen Ubuntu Server 24.04 LTS x64 (`--image`), 2 vCPU y 8 GiB (`Standard_D2s_v4`), autenticación por clave SSH (`--generate-ssh-keys` reutiliza tu clave de Cloud Shell o crea una), IP pública estándar, un NSG en la NIC **sin reglas de entrada** (`--nsg-rule NONE`) e identidad administrada asignada por el sistema (`--assign-identity`). Las tres opciones `--security-type`, `--enable-secure-boot` y `--enable-vtpm` activan **Trusted Launch** (arranque seguro y vTPM), el tipo de seguridad que Azure recomienda para imágenes de generación 2.

```bash
az vm create --resource-group "$RG" --name "$VM" --location "$LOCATION" \
  --image Canonical:ubuntu-24_04-lts:server:latest --size "$VM_SIZE" \
  --security-type TrustedLaunch --enable-secure-boot true --enable-vtpm true \
  --admin-username "$ADMIN_USER" --generate-ssh-keys \
  --public-ip-sku Standard --nsg-rule NONE \
  --assign-identity '[system]' -o table
```

**Resultado esperado.** Una fila con `VM running` y las IP pública y privada. Azure muestra un aviso de que la identidad no tiene acceso a nada porque no se indicó `--scope`, y sugiere asignarle el rol Contributor. **No lo hagas.** En esta práctica la identidad solo la usa Azure Monitor Agent para autenticarse, y la DCR asociada en 1.2 es lo que le permite enviar datos. Darle Contributor sobre el grupo le permitiría modificar todos sus recursos sin ninguna necesidad.

Si `az vm create` falla, lee el código del error. `QuotaExceeded` significa que tu suscripción no tiene cuota en esa familia: vuelve al paso 2. `SkuNotAvailable` con «Capacity Restrictions» significa que la región no tiene capacidad libre de ese tamaño en ese momento. En ambos casos, prueba `Standard_D2as_v4` (`standardDASv4Family`) o `Standard_D2s_v3` (`standardDSv3Family`) después de comprobar su cuota.

**Variables de la VM.** Este bloque obtiene los nombres de la NIC y del NSG y las dos IP, y define `vm_run`, que envía un script a la VM con **Run Command**. Run Command lo ejecuta dentro de Ubuntu como root, espera a que termine y devuelve `[stdout]` y `[stderr]`. Usa `vm_run` en todos los pasos que indiquen **VM Azure**.

```bash
export VM_ID=$(az vm show -g "$RG" -n "$VM" --query id -o tsv)
export NIC_ID=$(az vm show -g "$RG" -n "$VM" --query 'networkProfile.networkInterfaces[0].id' -o tsv)
export NIC=$(basename "$NIC_ID")
export NSG=$(basename "$(az network nic show --ids "$NIC_ID" --query networkSecurityGroup.id -o tsv)")
export PRIVATE_IP=$(az vm show -d -g "$RG" -n "$VM" --query privateIps -o tsv)
export PUBLIC_IP=$(az vm show -d -g "$RG" -n "$VM" --query publicIps -o tsv)
vm_run() {
  az vm run-command invoke -g "$RG" -n "$VM" --command-id RunShellScript \
    --scripts "$@" --query 'value[0].message' -o tsv
}
printf 'NIC: %s\nNSG: %s\nIP privada: %s\nIP pública: %s\n' "$NIC" "$NSG" "$PRIVATE_IP" "$PUBLIC_IP"
```

4. Crea en el NSG la regla entrante `web-aula`. Solo tu puesto puede llegar a TCP/80 de la IP privada de la VM. Usa el mismo puesto y conexión para las pruebas HTTP.

```bash
az network nsg rule create -g "$RG" --nsg-name "$NSG" -n web-aula --priority 300 \
  --direction Inbound --access Allow --protocol Tcp \
  --source-address-prefixes "$IP_PUESTO/32" --source-port-ranges '*' \
  --destination-address-prefixes "$PRIVATE_IP" --destination-port-ranges 80 -o table
az network nsg rule list -g "$RG" --nsg-name "$NSG" -o table
```

5. Prepara el script de instalación en Cloud Shell y ejecútalo en **VM Azure**. `vm_run @fichero` envía el contenido del fichero. La instalación tarda unos minutos y el comando no devuelve el control hasta que termina.

```bash
cat > instalar-nginx.sh <<'EOF'
set -e
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-v2 stress rsyslog
systemctl enable --now docker rsyslog
mkdir -p /opt/monitor-aula
cd /opt/monitor-aula
printf '%s\n' 'Inventario del aula disponible' > index.html
cat > compose.yaml <<'YAML'
services:
  web:
    image: nginx:stable-alpine
    restart: unless-stopped
    ports:
      - "80:80"
    volumes:
      - ./index.html:/usr/share/nginx/html/index.html:ro
YAML
docker compose up -d
docker compose ps
curl --retry 5 --retry-connrefused -fsS http://127.0.0.1/
EOF
vm_run @instalar-nginx.sh
echo "Abre desde tu puesto: http://$PUBLIC_IP/"
```

Desde tu navegador, abre `http://IP_PUBLICA_DE_LA_VM/`. Deberías leer **Inventario del aula disponible** tanto aquí como al final de la salida de `vm_run`. Anota la hora y el origen de ambas pruebas.


### 1.2. Llevar un evento del sistema operativo de la VM hasta Log Analytics

1. Crea el **Log Analytics workspace** y guarda sus dos identificadores. `WS_ID` es el ID de recurso, que usan las DCR y las alertas. `WS_GUID` es el ID del workspace, que usan las consultas. Instala también la extensión de la CLI que gestiona las DCR.

```bash
export WS=law-monitor-aula
az monitor log-analytics workspace create -g "$RG" -n "$WS" -l "$LOCATION" -o table
export WS_ID=$(az monitor log-analytics workspace show -g "$RG" -n "$WS" --query id -o tsv)
export WS_GUID=$(az monitor log-analytics workspace show -g "$RG" -n "$WS" --query customerId -o tsv)
az extension add --name monitor-control-service --upgrade -o none
```

2. Instala **Azure Monitor Agent** (AMA) en la VM. El agente se autentica con la identidad administrada de 1.1 y no recoge nada hasta que una DCR le indica qué enviar y a dónde.

```bash
az vm extension set -g "$RG" --vm-name "$VM" --name AzureMonitorLinuxAgent \
  --publisher Microsoft.Azure.Monitor --enable-auto-upgrade true -o table
```

3. Crea `dcr-syslog-aula` para Linux en la misma región. El JSON tiene las tres partes de toda DCR: **origen** (Syslog de la *facility* `local0` desde el nivel **Info**), **destino** (tu workspace) y **flujo** (qué origen va a qué destino). La asociación es lo que vincula la regla a la VM.

```bash
cat > dcr-syslog.json <<'JSON'
{
  "properties": {
    "dataSources": {
      "syslog": [
        {
          "name": "syslog-local0",
          "streams": ["Microsoft-Syslog"],
          "facilityNames": ["local0"],
          "logLevels": ["Info", "Notice", "Warning", "Error", "Critical", "Alert", "Emergency"]
        }
      ]
    },
    "destinations": {
      "logAnalytics": [
        { "name": "la-aula", "workspaceResourceId": "__WS_ID__" }
      ]
    },
    "dataFlows": [
      { "streams": ["Microsoft-Syslog"], "destinations": ["la-aula"] }
    ]
  }
}
JSON
sed -i "s|__WS_ID__|$WS_ID|" dcr-syslog.json
az monitor data-collection rule create -g "$RG" -n dcr-syslog-aula -l "$LOCATION" \
  --kind Linux --rule-file dcr-syslog.json -o table
export DCR_SYSLOG_ID=$(az monitor data-collection rule show -g "$RG" -n dcr-syslog-aula --query id -o tsv)
az monitor data-collection rule association create --name assoc-syslog-aula \
  --rule-id "$DCR_SYSLOG_ID" --resource "$VM_ID" -o table
```

4. Habilita la recogida de rendimiento desde dentro del sistema operativo de la VM con el perfil de **VM insights basado en logs**. `Percentage CPU`, de **VM → Metrics**, es una métrica de plataforma que Azure mide desde el host sin ningún agente. Estas métricas, en cambio, las recoge AMA dentro de Ubuntu, y por eso incluyen datos como la memoria disponible, que el host no ve. Usa la definición de DCR que publica Microsoft para VM insights, con el mismo workspace. El contador `\VmInsights\DetailedMetrics` es un conjunto predefinido (CPU, memoria, disco y red) que se escribe en la tabla `InsightsMetrics`. No lo mezcles con otros contadores en la misma DCR. Conserva la asociación de Syslog.

```bash
cat > dcr-vminsights.json <<'JSON'
{
  "properties": {
    "description": "Data collection rule for VM Insights.",
    "dataSources": {
      "performanceCounters": [
        {
          "name": "VMInsightsPerfCounters",
          "streams": ["Microsoft-InsightsMetrics"],
          "scheduledTransferPeriod": "PT1M",
          "samplingFrequencyInSeconds": 60,
          "counterSpecifiers": ["\\VmInsights\\DetailedMetrics"]
        }
      ]
    },
    "destinations": {
      "logAnalytics": [
        { "name": "VMInsightsPerf-Logs-Dest", "workspaceResourceId": "__WS_ID__" }
      ]
    },
    "dataFlows": [
      { "streams": ["Microsoft-InsightsMetrics"], "destinations": ["VMInsightsPerf-Logs-Dest"] }
    ]
  }
}
JSON
sed -i "s|__WS_ID__|$WS_ID|" dcr-vminsights.json
az monitor data-collection rule create -g "$RG" -n "MSVMI-$WS" -l "$LOCATION" \
  --rule-file dcr-vminsights.json -o table
export DCR_VMI_ID=$(az monitor data-collection rule show -g "$RG" -n "MSVMI-$WS" --query id -o tsv)
az monitor data-collection rule association create --name assoc-vminsights-aula \
  --rule-id "$DCR_VMI_ID" --resource "$VM_ID" -o table
```

5. Comprueba que la extensión terminó correctamente (`Succeeded`) y que la VM tiene las dos asociaciones. Después de la primera recogida, abre en el portal **VM → Monitoring → Insights → Performance** y localiza CPU, memoria disponible y disco. [Recogida de Syslog](https://learn.microsoft.com/en-us/azure/azure-monitor/vm/data-collection-syslog) · [Monitorización de la VM](https://learn.microsoft.com/en-us/azure/azure-monitor/vm/vm-enable-monitoring)

```bash
az vm extension show -g "$RG" --vm-name "$VM" -n AzureMonitorLinuxAgent --query provisioningState -o tsv
az monitor data-collection rule association list --resource "$VM_ID" -o table
```

Genera un evento reconocible en **VM Azure** después de asociar la DCR. Las comillas simples hacen que `$(date ...)` se evalúe dentro de la VM y no en Cloud Shell.

```bash
vm_run 'logger -p local0.info -t monitor-aula "inventario listo $(date -u +%FT%TZ)"' \
       'journalctl -t monitor-aula -n 1 --no-pager'
```

Define `kql`, que lanza una consulta KQL contra el workspace y muestra el resultado en tabla. Necesita la extensión `log-analytics` de la CLI, que está en preview. Ejecuta las dos consultas por separado. Si una consulta no devuelve filas, `-o table` no imprime nada. Entre crear la asociación y ver los primeros datos pasan entre 5 y 15 minutos, y el latido llega antes que las métricas. Si `Syslog` sigue vacío, verifica la *facility*, el nivel y el workspace de destino, y emite una marca nueva.

```bash
az extension add --name log-analytics --allow-preview true -o none
kql() { az monitor log-analytics query -w "$WS_GUID" --analytics-query "$1" -o table; }

kql 'Heartbeat
| where TimeGenerated > ago(1h) and Computer =~ "vm-monitor"
| summarize UltimoLatido=max(TimeGenerated), Muestras=count() by Computer, _ResourceId'

kql 'Syslog
| where TimeGenerated > ago(1h) and Computer =~ "vm-monitor"
| where ProcessName == "monitor-aula"
| project TimeGenerated, Computer, Facility, SeverityLevel, SyslogMessage
| order by TimeGenerated desc'
```

Si **Insights → Performance** no muestra datos o el portal no reconoce la configuración, comprueba la recogida directamente. Deberías ver los espacios de nombres `Processor`, `Memory`, `LogicalDisk` y `Network`.

```bash
kql 'InsightsMetrics
| where TimeGenerated > ago(30m) and Computer =~ "vm-monitor"
| summarize UltimaMuestra=max(TimeGenerated) by Namespace'
```

**Ver los resultados en el portal.** Las mismas consultas se pueden lanzar desde la consola de Azure:

1. Abre **Log Analytics workspaces → `law-monitor-aula` → Logs**. Usa el workspace y no **VM → Logs**: desde la VM, la consulta queda limitada a ese recurso y el panel lateral puede no mostrar las tablas aunque haya datos.
2. Logs se abre en *Simple mode*, que oculta el editor y la lista de tablas. Pasa a **KQL mode** con el selector de la parte superior derecha del editor. En el panel **Tables** aparecen `Heartbeat` y `Syslog`.
3. Pega la consulta y pulsa **Run**. Comprueba que el intervalo de tiempo incluye la hora del evento. Si la consulta tiene su propio filtro sobre `TimeGenerated`, el selector muestra *Set in query*.

Con `-o table`, la CLI ordena las columnas alfabéticamente y añade `TableName`. El portal respeta el orden del `project`.

**Resultado esperado.** Obtienes el último latido y una fila con el mensaje `inventario listo`. Compara el `_ResourceId` del latido con `echo "$VM_ID"`. Es el mismo recurso y solo puede cambiar el uso de mayúsculas. La regla de 1.5 usa `$VM_ID`.


### 1.3. Medir una carga conocida y construir el workbook

En **VM Azure**, marca el inicio y el fin del ejercicio.

```bash
cat > carga-cpu.sh <<'EOF'
date -u
logger -p local0.info -t monitor-aula "inicio cpu 10s"
stress --cpu "$(nproc)" --timeout 10s
logger -p local0.info -t monitor-aula "fin cpu 10s"
date -u
EOF
vm_run @carga-cpu.sh
```

1. Pasados dos o tres minutos, consulta la métrica de plataforma `Percentage CPU` con agregación **Average**, granularidad **1 minuto** (`--interval PT1M`) y los últimos 15 minutos. Anota el minuto y su valor. También puedes verlo en **VM → Metrics**. Si dos vCPU quedan saturadas durante diez segundos y permanecen ociosas los otros cincuenta, la media ideal ronda el **17 %**. El instante de muestreo, los límites del minuto y la actividad de fondo afectan al resultado.

```bash
az monitor metrics list --resource "$VM_ID" --metric "Percentage CPU" \
  --aggregation Average --interval PT1M \
  --start-time "$(date -u -d '-15 min' +%FT%TZ)" --end-time "$(date -u +%FT%TZ)" \
  --query 'value[0].timeseries[0].data[].{Minuto:timeStamp,Media:average}' -o table
```

2. En **VM Azure**, ejecuta la segunda prueba. Tarda 90 segundos. En **VM insights → Performance**, busca el intervalo anotado y compara CPU, memoria disponible y actividad de disco. Al interpretar la E/S ten en cuenta la caché y el muestreo. Anota qué cambio llegó a verse realmente.

```bash
cat > carga-mixta.sh <<'EOF'
logger -p local0.info -t monitor-aula "inicio carga mixta"
stress --cpu 1 --io 1 --vm 1 --vm-bytes 256M --hdd 1 --hdd-bytes 64M --timeout 90s
logger -p local0.info -t monitor-aula "fin carga mixta"
EOF
vm_run @carga-mixta.sh
```

3. El workbook se construye en el portal. Un workbook se guarda como un JSON serializado largo, y crearlo por CLI ocultaría justo lo que se practica aquí: los parámetros y cómo los usan los componentes. En **Monitor → Workbooks**, crea un libro vacío. Añade un parámetro de tiempo `Periodo` y un selector de recurso `Maquina` de selección única para la VM. Puedes obtener los valores con **Azure Resource Graph** y esta consulta: `Resources | where type =~ 'microsoft.compute/virtualmachines' | project value=id, label=name`. Selecciona tu VM.
4. Añade un componente **Metric**. Usa `Maquina` como recurso, `Periodo` como intervalo y `Percentage CPU` con media. Añade un componente **Query**, elige el workspace como origen y usa el intervalo del parámetro. Introduce esta consulta en el workbook. [Parámetros de recursos](https://learn.microsoft.com/en-us/azure/azure-monitor/visualize/workbooks-resources)

```kusto
Syslog
| where _ResourceId =~ "{Maquina}"
| where TimeGenerated {Periodo}
| where ProcessName == "monitor-aula"
| project TimeGenerated, Computer, SyslogMessage
| order by TimeGenerated asc
```

Guárdalo como **Carga de la VM del aula** en el grupo de prácticas. Cambia el intervalo para incluir primero la carga breve y después ambas cargas. Comprueba que gráfico y tabla responden juntos. Guarda la vista que permite a un compañero localizar el minuto de la prueba.


### 1.4. Network Watcher · La VM responde localmente, pero la página no abre

1. Comprueba que Network Watcher está habilitado en la región. Normalmente Azure lo crea solo en `NetworkWatcherRG` al desplegar la primera red. Si la lista sale vacía, habilítalo con los dos comandos comentados.

```bash
az network watcher list --query "[?location=='$LOCATION'].{Nombre:name,Grupo:resourceGroup}" -o table
# az group create --name NetworkWatcherRG --location "$LOCATION" -o none
# az network watcher configure --resource-group NetworkWatcherRG --locations "$LOCATION" --enabled true -o table
```

2. Ejecuta **IP flow verify**. Simula un paquete TCP entrante desde tu puesto (puerto de origen `51000`, que representa un puerto efímero del cliente) hacia el puerto 80 de la IP privada. Network Watcher evalúa las reglas del NSG sobre ese paquete sin enviar tráfico. Anota el veredicto (`Access`) y la regla que lo explica (`RuleName`). [Ejercicio de IP flow verify](https://learn.microsoft.com/en-us/azure/network-watcher/diagnose-vm-network-traffic-filtering-problem)

```bash
flujo_web() {
  az network watcher test-ip-flow -g "$RG" --vm "$VM" --nic "$NIC" \
    --direction Inbound --protocol TCP \
    --local "$PRIVATE_IP:80" --remote "$IP_PUESTO:51000" -o table
}
flujo_web
```

3. En el mismo NSG crea `bloqueo-web-aula` con prioridad **200** y acción **Denegar**. Copia origen, destino, protocolo y puertos de `web-aula`. Como 200 es menor que 300, esta regla se evalúa antes.

```bash
az network nsg rule create -g "$RG" --nsg-name "$NSG" -n bloqueo-web-aula --priority 200 \
  --direction Inbound --access Deny --protocol Tcp \
  --source-address-prefixes "$IP_PUESTO/32" --source-port-ranges '*' \
  --destination-address-prefixes "$PRIVATE_IP" --destination-port-ranges 80 -o table
```

Cuando se aplique, abre una **conexión nueva** desde el puesto: `curl --connect-timeout 5 http://IP_PUBLICA_DE_LA_VM/` (en PowerShell, `curl.exe`).

4. Repite **IP flow verify**, pide la página dentro de la VM y consulta el latido hasta ver uno posterior al bloqueo. Registra el resultado externo, la respuesta local, la hora del latido y la regla efectiva.

```bash
flujo_web
vm_run 'curl -fsS http://127.0.0.1/'
kql 'Heartbeat
| where TimeGenerated > ago(15m) and Computer =~ "vm-monitor"
| summarize UltimoLatido=max(TimeGenerated) by Computer'
```

5. Elimina **solo** `bloqueo-web-aula`. Repite el acceso desde el puesto y la verificación del flujo. La primera vuelve a mostrar la página y la segunda identifica la regla que permite TCP/80.

```bash
az network nsg rule delete -g "$RG" --nsg-name "$NSG" -n bloqueo-web-aula
flujo_web
```

### 1.5. Probar una alerta y su recuperación

Crea el grupo de acciones `ag-monitor-aula` con tu correo como notificación. Después envía una notificación de prueba. `--alert-type budget` solo elige la plantilla del correo de ejemplo. Guarda ese correo de prueba separado del aviso que producirá la regla.

```bash
export CORREO="TU_CORREO"
az monitor action-group create -g "$RG" -n ag-monitor-aula --short-name agaula \
  --action email correo-aula "$CORREO" -o table
export AG_ID=$(az monitor action-group show -g "$RG" -n ag-monitor-aula --query id -o tsv)
az monitor action-group test-notifications create -g "$RG" --action-group ag-monitor-aula \
  --alert-type budget --add-action email correo-aula "$CORREO"
```

**Regla `cpu-aula`.** Es una alerta de métrica sobre la VM: media de `Percentage CPU` en ventanas de 1 minuto, evaluada cada minuto, que dispara por encima del 50 % y se resuelve sola (`--auto-mitigate`) cuando deja de cumplirse.

```bash
az monitor metrics alert create -g "$RG" -n cpu-aula --scopes "$VM_ID" \
  --condition "avg Percentage CPU > 50" --window-size 1m --evaluation-frequency 1m \
  --auto-mitigate true --action "$AG_ID" --severity 3 -o table
```

**Regla `latido-aula`.** Es una alerta de búsqueda de logs sobre el workspace. La agregación sin agrupación conserva un recuento de cero cuando falta el latido. El filtro final produce una fila únicamente durante la ausencia. En `--condition`, `count` sobre el marcador `Latido` es la medida **Table rows**, con condición **mayor que 0** y ventana y frecuencia de 5 minutos. `--condition-query` sustituye el marcador por la consulta. Antes de crear la regla, comprueba que la consulta devuelve cero filas con latidos recientes.

```bash
az extension add --name scheduled-query --upgrade -o none
export Q_LATIDO="Heartbeat | where _ResourceId =~ '$VM_ID' | where TimeGenerated > ago(5m) | summarize Latidos=count() | where Latidos == 0"
kql "$Q_LATIDO"
az monitor scheduled-query create -g "$RG" -n latido-aula --scopes "$WS_ID" \
  --condition "count 'Latido' > 0 at least 1 violations out of 1 aggregated points" \
  --condition-query Latido="$Q_LATIDO" \
  --window-size 5m --evaluation-frequency 5m \
  --auto-mitigate true --action-groups "$AG_ID" --severity 2 -o table
az monitor metrics alert list -g "$RG" -o table
az monitor scheduled-query list -g "$RG" -o table
```

| Regla | Prueba y recuperación |
|---|---|
| `cpu-aula` | Una vez activa la regla, ejecuta en **VM Azure** `vm_run 'stress --cpu "$(nproc)" --timeout 240s'`. Observa el valor en **VM → Metrics** y el aviso en **Monitor → Alerts**. Deja finalizar la carga y comprueba la resolución tras las evaluaciones necesarias. |
| `latido-aula` | Detén y desasigna la VM con `az vm deallocate -g "$RG" -n "$VM"` y conserva ese estado hasta que se active el aviso. Iníciala de nuevo con `az vm start -g "$RG" -n "$VM"`. Verifica un nuevo latido con `kql`, la resolución y la página de Nginx desde el puesto. |

Registra la hora del último dato normal, de la primera evaluación en alerta, del correo y de la recuperación. Consulta el estado y el historial de las alertas en **Monitor → Alerts**. Si la regla figura como activada y el correo tarda, inspecciona el historial de la alerta y el grupo de acciones. [Consultas de ejemplo sobre Heartbeat](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/queries/heartbeat)


---

## 2. Google Cloud · Dos incidentes en una API de inventario

**Duración estimada: 40 minutos, reto incluido.** Trabajas en **Google Cloud Shell** con las variables del bloque 0. La API de inventario de 2025 se ha reescrito con **FastAPI** e instrumentado con **OpenTelemetry**. Mantiene las rutas, las respuestas y los dos interruptores de fallo, y ahora emite tres señales relacionadas entre sí:

- **Registros estructurados.** Cada evento es una línea JSON por la salida estándar. Cloud Run la guarda en `jsonPayload` e incluye el campo `logging.googleapis.com/trace`, que la vincula a la petición que la produjo.
- **Trazas.** El SDK de OpenTelemetry crea un span por petición y dos spans propios, `consultar_inventario` y `retardo_simulado`. Los envía por OTLP a la Telemetry API, y se consultan en Cloud Trace.
- **Métricas.** Las métricas integradas de Cloud Run y una métrica basada en logs que crearás en 2.3.

Cada respuesta incluye la cabecera `X-Trace-Id`, el identificador de la traza que la sirvió.

### 2.1. Descargar, desplegar y comprobar el contrato

Descarga los ficheros del repositorio del curso. La carpeta `inventario` contiene `app.py`, `requirements.txt` y `Dockerfile`.

```bash
export REPO_URL="https://github.com/USUARIO_INSTRUCTOR/REPO_PRACTICAS.git"
mkdir -p ~/monitor-aula && cd ~/monitor-aula
rm -rf repo && git clone --depth 1 "$REPO_URL" repo
cp -r repo/monitorizacion-gcp/inventario .
cd ~/monitor-aula/inventario
ls -l
```

Antes de desplegar, localiza en `app.py` tres puntos: dónde se configura el exportador OTLP, la función `log()` que escribe el JSON y el bloque `if qty is None`, que devuelve HTTP 200 con `qty: -1` a propósito.

Habilita las APIs de trazas y crea dos cuentas dedicadas. La de compilación construye la imagen desde el código fuente. La de ejecución solo necesita escribir trazas: los registros que salen por stdout los recoge Cloud Run sin ningún rol adicional. Tu usuario necesita poder usar ambas cuentas (`iam.serviceAccounts.actAs`) e invocar el servicio. [Roles para desplegar Cloud Run desde código fuente](https://docs.cloud.google.com/run/docs/reference/iam/roles) · [Exportar trazas a la Telemetry API](https://docs.cloud.google.com/trace/docs/migrate-to-otlp-endpoints)

```bash
gcloud services enable telemetry.googleapis.com cloudtrace.googleapis.com
export BUILD_SA="monitor-build@$PROJECT_ID.iam.gserviceaccount.com"
export RUN_SA="monitor-api@$PROJECT_ID.iam.gserviceaccount.com"
gcloud iam service-accounts create monitor-build --display-name="Compilación del aula"
gcloud iam service-accounts create monitor-api --display-name="API de inventario"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$BUILD_SA" --role=roles/run.builder --condition=None
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$RUN_SA" --role=roles/telemetry.tracesWriter --condition=None
echo "Esperando a que IAM propague las cuentas y los roles…"
sleep 60
gcloud iam service-accounts describe "$BUILD_SA" --format='value(email)'
gcloud run deploy "$SERVICE" --source=. --region="$REGION" \
  --build-service-account="projects/$PROJECT_ID/serviceAccounts/$BUILD_SA" \
  --service-account="$RUN_SA" --no-allow-unauthenticated --max-instances=2 \
  --no-cpu-throttling
```

`--no-cpu-throttling` mantiene la CPU asignada aunque no haya peticiones en curso. Por defecto, Cloud Run la limita en cuanto se envía la respuesta, y el SDK de OpenTelemetry exporta los spans desde un hilo en segundo plano: sin CPU, el envío se queda colgado y las trazas no llegan. A cambio, la instancia se factura mientras está viva y no solo durante las peticiones. Con `--max-instances=2` y el borrado de 4.2, el coste de la práctica es mínimo.

Si el despliegue ofrece crear el repositorio regional `cloud-run-source-deploy`, acepta y anota si lo ha creado tu grupo. IAM tiene consistencia eventual: una cuenta recién creada y sus roles pueden tardar en ser efectivos. La cuenta de compilación es la crítica, porque Cloud Build la usa nada más empezar. Por eso el bloque espera 60 segundos y comprueba que la cuenta ya es visible antes de desplegar. Si aun así aparece un error de permisos o «service account does not exist», comprueba la identidad mencionada en el error, espera un minuto más y repite solo el `gcloud run deploy`.

Define estas funciones para el resto de la sección. `pedir` imprime el cuerpo, el código HTTP, la duración y el identificador de la traza. Renueva el token con `renovar_token` si una sesión larga empieza a devolver 401. Si se reinicia Cloud Shell, vuelve a ejecutar las variables del bloque 0, las dos `export` de las cuentas y este bloque.

```bash
export URL=$(gcloud run services describe "$SERVICE" --region="$REGION" --format='value(status.url)')
renovar_token() { TOKEN=$(gcloud auth print-identity-token); }
pedir() {
  curl -sS -H "Authorization: Bearer $TOKEN" \
    -w '\nHTTP %{http_code} · %{time_total} s · traza %header{x-trace-id}\n' "$URL$1"
}
revision() {
  gcloud run services describe "$SERVICE" --region="$REGION" \
    --format='value(status.latestReadyRevisionName)'
}
logs_traza() {
  gcloud logging read "trace=\"projects/$PROJECT_ID/traces/$1\"" --freshness=1h --order=asc \
    --format='table(timestamp, severity, httpRequest.status, httpRequest.latency, jsonPayload.message, resource.labels.revision_name)'
}
renovar_token
revision
pedir /inventory
pedir /inventory/I-1
pedir /healthy
```

**Resultado esperado.** `/inventory` devuelve `[{"I-1":10,"I-2":20,"I-3":30}]`. Para `I-1` obtienes `{"productid":"I-1","qty":10}`. La ruta `/healthy` devuelve `All Izz Well`. Las tres responden HTTP 200. Las dos rutas de inventario muestran un identificador de traza de 32 caracteres hexadecimales. `/healthy` no lo muestra, porque está excluida de las trazas: las comprobaciones de salud se llaman con mucha frecuencia y llenarían Trace Explorer de ruido. Anota la revisión, el intervalo UTC y la duración de la segunda petición como referencia.

### 2.2. Seguir un producto desconocido: petición, traza y registro 

Crea una referencia única y pide ese producto. Guarda el identificador de traza que devuelve la respuesta.

```bash
export PRODUCTO="AULA-$(date -u +%H%M%S)"
date -u
pedir "/inventory/$PRODUCTO"
export TRAZA="PEGA_AQUI_EL_ID_DE_TRAZA"
```

**Resultado esperado.** La respuesta incluye tu referencia y `"qty":-1`, con HTTP **200**. Para el cliente, la petición ha funcionado.

**Registros de la traza.** Pasado un minuto, recupera todas las entradas que comparten esa traza. Deben aparecer dos: el registro de la petición que escribe Cloud Run, con estado y latencia, y el registro de la aplicación, con severidad `WARNING` y el mensaje `Producto desconocido`. Si solo ves una, espera la ingesta y repite el comando. [Registros de Cloud Run](https://docs.cloud.google.com/run/docs/logging)

```bash
logs_traza "$TRAZA"
echo "trace=\"projects/$PROJECT_ID/traces/$TRAZA\""
```

En **Logging → Logs Explorer**, pega el filtro que imprime el `echo` y ejecútalo. Abre la entrada de la aplicación y localiza `jsonPayload.event`, `jsonPayload.productid` y `trace`. Abre después la entrada de la petición: Logs Explorer agrupa bajo ella las entradas de la aplicación que comparten la traza.

**Traza.** Desde la entrada de la petición, abre los detalles de la traza, o busca el identificador en **Trace → Trace Explorer**. Identifica el span del servidor `GET /inventory/{productid}`, su hijo `consultar_inventario` y sus atributos `inventario.producto` e `inventario.encontrado`. Compara la duración de ambos spans con la latencia del registro de la petición. [Trazas en Cloud Run](https://docs.cloud.google.com/run/docs/trace)

Los spans se envían por lotes cada pocos segundos, así que la traza tarda entre 10 y 30 segundos en aparecer. En Trace Explorer verás también spans sin servicio de OpenTelemetry, con la ruta como nombre: los crea la propia plataforma de Cloud Run, que solo muestrea por su cuenta una petición cada diez segundos por instancia. Por eso la aplicación usa su propio muestreador al 100 %. Cuando una traza tenga los dos tipos de span, compara sus duraciones: la diferencia es tiempo que la petición pasa fuera del contenedor.

### 2.3. Contar los productos desconocidos 

Crea la métrica basada en logs antes de generar la tanda que vas a contar. El filtro usa el campo estructurado `jsonPayload.event` y no una subcadena del mensaje. [Métricas basadas en logs](https://docs.cloud.google.com/logging/docs/logs-based-metrics)

```bash
# renovar_token   # si las peticiones devuelven 401: el token caduca a la hora
gcloud logging metrics create inventario_desconocido \
  --description="Consultas de inventario a productos desconocidos" \
  --log-filter='resource.type="cloud_run_revision" AND resource.labels.service_name="inventario-monitor" AND jsonPayload.event="producto_desconocido"'
for i in 1 2 3; do pedir "/inventory/$PRODUCTO-$i"; done
for i in $(seq 1 40); do pedir /inventory/I-1 > /dev/null; sleep 1; done
```

La segunda tanda genera tráfico válido para tener una referencia de latencia. Mientras termina, abre **Monitoring → Metrics Explorer**, elige el recurso **Cloud Run Revision** y la métrica `logging.googleapis.com/user/inventario_desconocido`. Por defecto verás una tasa por segundo: 0,05/s equivale a 3 entradas en un minuto. Para ver recuentos, en **Aggregation → Configure aligner** elige **Alignment function: Delta** y **Grouping: Sum / None**, y en **Add query element → Min Interval** pon **1 m**. Busca las tres peticiones nuevas, que pueden repartirse entre dos minutos.

### 2.4. Laboratorio de alertas: predecir, provocar y recuperar 

Crea las dos alertas antes de provocar los incidentes. Cada política tiene una condición: un filtro que elige la serie, una agregación que la resume por minuto y un umbral. No llevan canal de notificación: los incidentes se consultan en **Monitoring → Alerting → Incidents**. Las políticas tardan unos minutos en empezar a evaluar. [Políticas de alerta](https://docs.cloud.google.com/monitoring/alerts/policies-in-json)

```bash
gcloud monitoring policies create --display-name=aula-productos --combiner=OR \
  --condition-display-name="Más de 2 productos desconocidos en 1 minuto" \
  --condition-filter='resource.type="cloud_run_revision" AND resource.labels.service_name="inventario-monitor" AND metric.type="logging.googleapis.com/user/inventario_desconocido"' \
  --aggregation='{"alignmentPeriod":"60s","perSeriesAligner":"ALIGN_DELTA","crossSeriesReducer":"REDUCE_SUM"}' \
  --if='> 2' --duration=0s --trigger-count=1
gcloud monitoring policies create --display-name=aula-latencia --combiner=OR \
  --condition-display-name="p95 de respuestas 2xx por revisión > 500 ms" \
  --condition-filter='resource.type="cloud_run_revision" AND resource.labels.service_name="inventario-monitor" AND metric.type="run.googleapis.com/request_latencies" AND metric.labels.response_code_class="2xx"' \
  --aggregation='{"alignmentPeriod":"60s","perSeriesAligner":"ALIGN_DELTA","crossSeriesReducer":"REDUCE_PERCENTILE_95","groupByFields":["resource.label.revision_name"]}' \
  --if='> 500' --duration=0s --trigger-count=1
gcloud monitoring policies list --filter='displayName:"aula-"' --format='table(displayName, enabled)'
```

Copia esta tabla y rellena la columna **Predicción** antes de cada prueba: qué alerta se activará y qué señal lo mostrará (registro, métrica o traza). Registra el incidente real en **Alerting → Incidents**. Si no coincide con lo previsto, conserva el gráfico, su unidad y la ventana evaluada.

| Prueba | Predicción: alerta y señal | Observado: HTTP, cuerpo, métrica, traza y revisión | Evidencia de recuperación |
|---|---|---|---|
| A · Producto desconocido | | | |
| B · Inventario lento | | | |

**A. Producto desconocido.** Con las políticas ya activas, lanza la tanda siguiente y comprueba el estado de `/healthy` durante la prueba. Vuelve a pedir `I-1` y observa el contador en Metrics Explorer: tras la última consulta desconocida, la serie no baja a cero, simplemente deja de tener puntos. Compara la recuperación funcional con el estado del incidente de `aula-productos`: ¿cómo evalúa la política un minuto sin datos?

```bash
renovar_token
for i in $(seq 1 10); do pedir "/inventory/$PRODUCTO-A-$i"; done
pedir /healthy
pedir /inventory/I-1
```

**B. Inventario lento.** Activa `delay`. La aplicación añade una espera aleatoria de menos de un segundo dentro del span `retardo_simulado`. Comprueba en **Cloud Run → Revisions** que la revisión nueva recibe el 100 % del tráfico y anota su nombre. Descuenta la primera petición de arranque al comparar peticiones individuales.

```bash
gcloud run services update "$SERVICE" --region="$REGION" --update-env-vars=delay=true
revision
for i in $(seq 1 100); do pedir /inventory/I-1; sleep 1; done
pedir /healthy
```

En **Metrics Explorer**, elige **Cloud Run Revision** y `run.googleapis.com/request_latencies`, con percentil 95 agrupado por `revision_name`, y compara las dos revisiones. Lee el p95 junto al volumen de peticiones (`run.googleapis.com/request_count`): con pocas peticiones por minuto, una sola lenta mueve el percentil. Comprueba si se superó el umbral de `aula-latencia` y cuándo se abrió el incidente. Después elige una petición lenta de la tanda y abre su traza: localiza `retardo_simulado` y comprueba qué parte de la latencia explica. Para recuperar el servicio, elimina la variable. La nueva aplicación interpreta `delay=false` como desactivado, pero eliminarla devuelve el servicio a su configuración original.

```bash
gcloud run services update "$SERVICE" --region="$REGION" --remove-env-vars=delay
revision
for i in $(seq 1 40); do pedir /inventory/I-1 > /dev/null; sleep 1; done
```

### Reto de Cloud Run

Una guardia solo comprueba cada minuto que `/healthy` responde HTTP 200. ¿Habría detectado alguno de tus dos incidentes? Propón una comprobación que detecte al menos uno.

**Pistas:**

- Compara en las trazas qué código ejecuta `/healthy` y qué ejecuta `/inventory/I-1`.
- Una comprobación útil fija la ruta, el código HTTP esperado, un campo del JSON con su valor y un tiempo máximo de respuesta.
- La prueba A devuelve HTTP 200. ¿Qué señal de las tres la delata?

**Entrega:** la tabla de 2.4 rellena y tu comprobación descrita en dos o tres líneas.


## 3. Grafana · Ver las métricas de Cloud Run desde fuera de Google Cloud

**Duración estimada: 30 minutos, reto incluido.** Trabajas en **Google Cloud Shell** con las variables del bloque 0 y las funciones de 2.1 (`renovar_token`, `pedir`). El servicio `inventario-monitor` de la sección 2 debe seguir desplegado.

Levantarás Grafana en un contenedor sobre una VM con IP pública, lo conectarás a Cloud Monitoring con la identidad de la propia VM y reproducirás un gráfico de Metrics Explorer. Al terminar, destruirás la VM. No hace falta ninguna clave: Grafana obtiene sus credenciales del servidor de metadatos de la VM.

### 3.1. Crear la identidad y la VM con Grafana 

Trabaja en la carpeta `~/monitor-aula/grafana-aula`, donde guardarás el script de arranque. Crea una cuenta de servicio solo para Grafana, con dos roles de solo lectura:

- **Monitoring Viewer** (`roles/monitoring.viewer`): leer métricas y la configuración de Monitoring. Es el único rol que cita la documentación de Grafana.
- **Browser** (`roles/browser`): ver los metadatos del proyecto. Grafana rellena el desplegable **Project** con la API de Cloud Resource Manager, que solo devuelve los proyectos en los que la cuenta tiene `resourcemanager.projects.get`. Sin este rol la lista sale vacía y el editor no deja elegir servicio, aunque la lectura de métricas funcione.

La documentación de Grafana pide además que estén habilitadas las APIs de Monitoring y de Cloud Resource Manager; el bloque 0 ya las habilitó. [Configurar la fuente de datos de Google Cloud Monitoring](https://grafana.com/docs/grafana/latest/datasources/google-cloud-monitoring/configure/)

```bash
mkdir -p ~/monitor-aula/grafana-aula && cd ~/monitor-aula/grafana-aula
export GRAFANA_VM=grafana-aula
export GRAFANA_SA="monitor-grafana@$PROJECT_ID.iam.gserviceaccount.com"
export GRAFANA_PASS=$(openssl rand -hex 8)
gcloud iam service-accounts create monitor-grafana --display-name="Lectura de métricas para Grafana"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$GRAFANA_SA" --role=roles/monitoring.viewer --condition=None
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$GRAFANA_SA" --role=roles/browser --condition=None
gcloud services list --enabled --filter='config.name:(monitoring.googleapis.com cloudresourcemanager.googleapis.com)' \
  --format='value(config.name)'
```

Abre el puerto 3000 en la red `default` solo para las VMs con la etiqueta `grafana-aula`. El acceso es público durante unos minutos: Grafana arranca con una contraseña de administrador aleatoria y la VM se destruye en 3.4. Si quieres limitarlo, cambia `0.0.0.0/0` por la IPv4 de tu puesto seguida de `/32`.

```bash
gcloud compute networks describe default --format='value(name)'
gcloud compute firewall-rules create grafana-aula-3000 --network=default \
  --allow=tcp:3000 --source-ranges=0.0.0.0/0 --target-tags=grafana-aula
```

Si el primer comando falla, el proyecto no tiene red `default` y hay que crearla con `gcloud compute networks create default --subnet-mode=auto` y una regla que permita SSH antes de seguir.

Prepara el script de arranque. Compute Engine lo ejecuta como root en cada arranque: instala Docker y lanza la imagen oficial de Grafana fijada a una versión concreta. El delimitador `EOF` va sin comillas, así que Cloud Shell sustituye `$GRAFANA_PASS` al escribir el fichero. [Grafana en Docker](https://grafana.com/docs/grafana/latest/setup-grafana/installation/docker/)

```bash
cat > ~/monitor-aula/grafana-aula/grafana-startup.sh <<EOF
#!/bin/bash
apt-get update
apt-get install -y docker.io
systemctl enable --now docker
docker rm -f grafana 2>/dev/null
docker run -d --name grafana --restart unless-stopped -p 3000:3000 \
  -e GF_SECURITY_ADMIN_PASSWORD='$GRAFANA_PASS' grafana/grafana:13.3.2
EOF
sleep 30
gcloud iam service-accounts describe "$GRAFANA_SA" --format='value(email)'
gcloud compute instances create "$GRAFANA_VM" --zone="$ZONE" --machine-type=e2-small \
  --image-family=debian-12 --image-project=debian-cloud --network=default \
  --tags=grafana-aula --service-account="$GRAFANA_SA" --scopes=cloud-platform \
  --metadata-from-file=startup-script="$HOME/monitor-aula/grafana-aula/grafana-startup.sh"
```

La VM usa `monitor-grafana` como identidad. El ámbito OAuth `cloud-platform` no limita por sí mismo qué puede hacer la VM: lo que la cuenta puede leer lo decide su rol IAM. Si en lugar de `cloud-platform` eligieras ámbitos sueltos, Grafana necesitaría como mínimo el de Cloud Monitoring.

Espera a que Grafana responda. Como el puerto es público, puedes comprobarlo directamente desde Cloud Shell. La primera vez tarda dos o tres minutos: la VM instala Docker y descarga la imagen.

```bash
export GRAFANA_IP=$(gcloud compute instances describe "$GRAFANA_VM" --zone="$ZONE" \
  --format='value(networkInterfaces[0].accessConfigs[0].natIP)')
for i in $(seq 1 30); do curl -fsS "http://$GRAFANA_IP:3000/api/health" && break; sleep 10; done
echo; echo "Grafana: http://$GRAFANA_IP:3000 · usuario admin · contraseña $GRAFANA_PASS"
```

**Resultado esperado.** `/api/health` devuelve un JSON con `"database": "ok"` y la versión `13.3.2`. Si tras cinco minutos no responde, entra en la VM por SSH desde Cloud Shell y mira el contenedor y el script de arranque:

```bash
gcloud compute ssh "$GRAFANA_VM" --zone="$ZONE" \
  --command='sudo docker ps; sudo docker logs grafana --tail 20; sudo journalctl -u google-startup-scripts --no-pager | tail -20'
```

### 3.2. Conectar Grafana a Cloud Monitoring 

1. En el navegador de tu puesto, abre `http://IP_DE_GRAFANA:3000` y entra con `admin` y la contraseña que imprimió Cloud Shell.
2. Ve a **Connections → Add new connection**, busca **Google Cloud Monitoring** y pulsa **Add new data source**.
3. Configura la autenticación:

| Campo | Valor |
|---|---|
| **Authentication type** | **GCE Default Service Account**. Grafana pide el token de la cuenta de la VM al servidor de metadatos, sin claves ni ficheros. |
| **Default project** | El ID de tu proyecto (`echo $PROJECT_ID`). |
| **Service account impersonation** | Desactivado. La VM ya es `monitor-grafana`: no hay otra cuenta que suplantar. |

4. Pulsa **Save & test**.

**Resultado esperado.** Un mensaje que confirma que la consulta a la API de Cloud Monitoring ha funcionado. Si aparece un error, revisa los registros del plugin desde Cloud Shell:

```bash
gcloud compute ssh "$GRAFANA_VM" --zone="$ZONE" \
  --command='sudo docker logs grafana 2>&1 | grep -iE "stackdriver" | tail -5'
```

| Error en el registro | Causa |
|---|---|
| `impersonate: status code 403 … iam.serviceAccounts.getAccessToken` | La suplantación está activada. Desactívala: la cuenta no tiene permiso para suplantarse a sí misma. |
| `403` en `monitoring.googleapis.com` | Falta `roles/monitoring.viewer`, la VM no usa `monitor-grafana` o el rol aún no se ha propagado. |
| **Project** vacío en el editor | Falta `roles/browser` o la API de Cloud Resource Manager. |

[Autenticación con Google](https://grafana.com/docs/grafana/latest/datasources/google-cloud-monitoring/google-authentication/)

### 3.3. Reproducir el recuento de peticiones y contrastar un punto 

Genera tráfico reciente para tener puntos completos que comparar. Anota la revisión que lo recibe.

```bash
renovar_token
revision
for i in $(seq 1 40); do pedir /inventory/I-1 > /dev/null; sleep 1; done
date -u
```

Construye el panel en Grafana:

1. **Dashboards → New → New dashboard.**
2. En el selector de tiempo (**Last 6 hours**), abre **Change time settings**, pon **Time zone: UTC** y elige un intervalo absoluto de unos 15 minutos que incluya la tanda.
3. Deja **Auto grid** y, en el panel lateral **Add**, pulsa **Panel**. Se abre **Edit panel** con la consulta en la parte inferior y la fuente de datos Google Cloud Monitoring.
4. Con **Query type: Builder**, elige **Project** (tu proyecto), **Service: Run** (Grafana nombra los servicios por el prefijo de la métrica, `run.googleapis.com`) y **Metric name: Request Count**.
5. Observa el gráfico antes de tocar nada: Grafana aplica **Pre-processing: Rate**, así que muestra peticiones por segundo, y separa una serie por cada código de respuesta (verás también los 401 si algún token caducó). Es el mismo efecto que viste en Metrics Explorer en 2.3.
6. Ajusta la consulta como indica la tabla para obtener un recuento por minuto y una serie por revisión.
7. En las opciones del panel, a la derecha, pon como título **Peticiones por minuto**. Pulsa **Save** y guarda el dashboard como **Inventario · peticiones por minuto**.

En **Metrics Explorer**, configura el mismo gráfico, en **UTC** y con el mismo intervalo. [Editor de consultas](https://grafana.com/docs/grafana/latest/datasources/google-cloud-monitoring/query-editor/)

| Ajuste | Grafana | Metrics Explorer |
|---|---|---|
| Recurso y métrica | **Service:** Run · **Metric name:** Request Count | **Cloud Run Revision** · `run.googleapis.com/request_count` |
| Filtro | **Filter → +** · `service_name = inventario-monitor` | `service_name = inventario-monitor` |
| Recuento por minuto | **Pre-processing:** None · **Alignment function:** delta · **Alignment period:** 1m | **Configure aligner → Delta** · **Min Interval:** 1 m |
| Agrupación | **Group by:** `revision_name` · **Group by function:** sum | **Grouping:** Sum por `revision_name` |
| Leyenda | **Alias by:** `{{resource.label.revision_name}}` | Automática |

Elige un minuto completo dentro de la tanda y lee su valor en las dos herramientas, con el cursor o en la vista de tabla. Completa la evidencia:

| Revisión | Minuto (UTC) | Metrics Explorer | Grafana | Explicación si difieren |
|---|---|---:|---:|---|
| | | | | |

Si los valores no coinciden, compara primero la unidad (recuento o tasa por segundo), después los límites del minuto y por último si alguna de las dos vistas separa las series por código de respuesta.

### 3.4. Destruir la VM y la identidad 

Si quieres conservar el dashboard, expórtalo como JSON desde su menú **Export**. Después destruye todo lo creado en esta sección:

```bash
gcloud compute instances delete "$GRAFANA_VM" --zone="$ZONE" --quiet
gcloud compute firewall-rules delete grafana-aula-3000 --quiet
gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$GRAFANA_SA" --role=roles/monitoring.viewer --condition=None
gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$GRAFANA_SA" --role=roles/browser --condition=None
gcloud iam service-accounts delete "$GRAFANA_SA" --quiet
gcloud compute instances list --filter="name=$GRAFANA_VM"
gcloud compute firewall-rules list --filter='name=grafana-aula-3000'
```

Las dos últimas consultas no deben devolver nada. El disco de arranque se borra con la VM.

### Reto de Grafana

Un compañero ha reproducido el mismo gráfico, pero para el minuto en que tú lees **36** peticiones, su panel muestra **0,6**. ¿Qué ajuste ha cambiado y cómo recuperarías tu valor a partir del suyo?
**Pistas:**

- Divide un valor entre el otro y compáralo con la duración del periodo de alineación.
- Recuerda qué mostraba Grafana en el paso 5 de 3.3, antes de cambiar **Pre-processing**.
- Mira la unidad del eje Y en el panel de tu compañero.
  

## 4. Retirar todos los recursos y verificar

**Duración estimada: 10 minutos.** Antes de borrar, exporta o captura lo que quieras conservar: el workbook de Azure, la tabla de predicciones de 2.4 y el punto contrastado de 3.3. Esta sección borra todo lo que crearon las secciones 1 a 3 y comprueba que no queda nada facturando ni expuesto. Los registros, métricas y trazas ya ingeridos se quedan en sus servicios hasta que caduca su retención: no generan coste adicional y no hace falta borrarlos.

| Sección | Recursos creados |
|---|---|
| 1 · Azure | Grupo `rg-monitor-aula`: VM `vm-monitor` con su disco, NIC, NSG, IP pública y red virtual; workspace `law-monitor-aula`; DCR `dcr-syslog-aula` y `MSVMI-law-monitor-aula`; grupo de acciones `ag-monitor-aula`; alertas `cpu-aula` y `latido-aula`; workbook **Carga de la VM del aula**. |
| 2 · Cloud Run | Servicio `inventario-monitor` y sus revisiones; imágenes en Artifact Registry y código fuente en Cloud Storage; métrica `inventario_desconocido`; políticas `aula-productos` y `aula-latencia`; cuentas `monitor-build` y `monitor-api` con sus roles. |
| 3 · Grafana | VM `grafana-aula`, regla `grafana-aula-3000` y cuenta `monitor-grafana` con dos roles. Ya se borraron en 3.4; aquí solo se verifica. |

### 4.1. Azure

En **Azure Cloud Shell**, vuelve a definir las variables del bloque 0 si se reinició la sesión. Comprueba la suscripción y lista lo que contiene el grupo antes de borrarlo.

```bash
export RG=rg-monitor-aula
export WS=law-monitor-aula
az account show --query name -o tsv
az resource list --resource-group "$RG" --query "[].{Nombre:name,Tipo:type}" -o table
```

Borra primero el workspace de forma definitiva. Un workspace eliminado sin `--force` queda 14 días en borrado temporal y reserva su nombre, así que no podrías repetir la práctica con el mismo nombre hasta que caduque. Después borra el grupo: se lleva la VM, la red, las DCR y sus asociaciones, el grupo de acciones, las dos alertas y el workbook guardado en él. El comando pide confirmación y tarda unos minutos.

```bash
az monitor log-analytics workspace delete -g "$RG" -n "$WS" --force true --yes
az group delete --name "$RG"
az group exists --name "$RG"
```

**Resultado esperado.** `false`. Comprueba después que ningún asistente del portal dejó recursos de la práctica fuera del grupo. Las tres consultas deben salir vacías. Si el workbook aparece en otro grupo, bórralo desde **Monitor → Workbooks**.

```bash
az monitor data-collection rule list \
  --query "[?name=='dcr-syslog-aula' || starts_with(name,'MSVMI-')].{Nombre:name,Grupo:resourceGroup}" -o table
az monitor action-group list --query "[?name=='ag-monitor-aula'].{Nombre:name,Grupo:resourceGroup}" -o table
az resource list --resource-type microsoft.insights/workbooks --query "[].{Grupo:resourceGroup,Id:name}" -o table
```

Conserva `NetworkWatcherRG` y su Network Watcher regional: es un componente compartido de la suscripción, no genera coste por sí mismo y Azure lo vuelve a necesitar en cuanto existe una red en la región.

### 4.2. Google Cloud

En **Google Cloud Shell**, vuelve a definir las variables del bloque 0 si se reinició la sesión. Este bloque define las tres cuentas de la práctica para no depender de las variables de las secciones 2 y 3.

```bash
gcloud config get-value project
export BUILD_SA="monitor-build@$PROJECT_ID.iam.gserviceaccount.com"
export RUN_SA="monitor-api@$PROJECT_ID.iam.gserviceaccount.com"
export GRAFANA_SA="monitor-grafana@$PROJECT_ID.iam.gserviceaccount.com"
```

**Monitorización y servicio.** Borra primero las políticas, para que no abran incidentes mientras desaparece el servicio, después la métrica basada en logs y por último el servicio de Cloud Run con todas sus revisiones. Recuerda que cada política se factura por condición y mes.

```bash
for p in $(gcloud monitoring policies list --filter='displayName:"aula-"' --format='value(name)'); do
  gcloud monitoring policies delete "$p" --quiet
done
gcloud logging metrics delete inventario_desconocido --quiet
gcloud run services delete "$SERVICE" --region="$REGION" --quiet
```

**Imágenes y código fuente.** `gcloud run deploy --source` dejó la imagen en el repositorio `cloud-run-source-deploy` de Artifact Registry y el código comprimido en un bucket de Cloud Storage. Borra solo lo de `inventario-monitor`. Elimina el repositorio o el bucket únicamente si se crearon en esta práctica y quedan vacíos: pueden ser compartidos por otras prácticas del curso.

```bash
gcloud artifacts docker images delete \
  "$REGION-docker.pkg.dev/$PROJECT_ID/cloud-run-source-deploy/$SERVICE" --delete-tags --quiet
gcloud artifacts docker images list "$REGION-docker.pkg.dev/$PROJECT_ID/cloud-run-source-deploy"
gcloud storage buckets list --format='value(name)' | grep -E 'run-sources|cloudbuild'
```

Si aparece un bucket, lista su contenido con `gcloud storage ls -r gs://NOMBRE_DEL_BUCKET | grep "$SERVICE"` y borra solo esos objetos con `gcloud storage rm`.

**Restos de Grafana.** Si completaste 3.4, estos comandos solo avisan de que los recursos no existen.

```bash
gcloud compute instances delete grafana-aula --zone="$ZONE" --quiet
gcloud compute firewall-rules delete grafana-aula-3000 --quiet
```

**Permisos y cuentas.** Retira cada rol antes de borrar su cuenta. Si se borra la cuenta primero, la vinculación queda en la política del proyecto como `deleted:serviceAccount:…` y hay que limpiarla a mano.

```bash
for par in "$BUILD_SA roles/run.builder" "$RUN_SA roles/telemetry.tracesWriter" \
           "$GRAFANA_SA roles/monitoring.viewer" "$GRAFANA_SA roles/browser"; do
  set -- $par
  gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:$1" --role="$2" --condition=None --quiet > /dev/null \
    && echo "Retirado $2 de $1"
done
for sa in "$BUILD_SA" "$RUN_SA" "$GRAFANA_SA"; do
  gcloud iam service-accounts delete "$sa" --quiet
done
```

**Verificación.** Todas las consultas deben salir vacías. La última revisa la política IAM del proyecto en busca de vinculaciones de las cuentas `monitor-`, incluidas las que hayan quedado como `deleted:`.

```bash
gcloud run services list --region="$REGION" --filter="metadata.name=$SERVICE"
gcloud monitoring policies list --filter='displayName:"aula-"' --format='value(displayName)'
gcloud logging metrics list --filter='name=inventario_desconocido'
gcloud compute instances list --filter='name=grafana-aula'
gcloud compute firewall-rules list --filter='name=grafana-aula-3000'
gcloud iam service-accounts list --filter='email~^monitor-' --format='value(email)'
gcloud projects get-iam-policy "$PROJECT_ID" --flatten='bindings[].members' \
  --filter='bindings.members~monitor-' --format='table(bindings.role, bindings.members)'
```

Las APIs habilitadas en el bloque 0 y en 2.1 pueden quedarse activas: habilitarlas no tiene coste. Si usaste `gcloud compute ssh` en la sección 3 y el proyecto no tiene OS Login, gcloud añadió tu clave pública a los metadatos del proyecto. Revísala con `gcloud compute project-info describe --format='value(commonInstanceMetadata.items)'` y, si el proyecto es solo tuyo, retírala desde **Compute Engine → Metadata → SSH keys**.

### 4.3. Cloud Shell

Los ficheros de la práctica en las dos Cloud Shell (`~/monitor-aula`) no generan coste. Bórralos si no vas a repetirla:

```bash
rm -rf ~/monitor-aula
```

**Comprobación de cierre.** El grupo `rg-monitor-aula` ya no existe, todas las consultas de 4.2 salen vacías y conservas las evidencias exportadas antes de empezar.



