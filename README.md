# kta-device-bridge

Saha ölçüm cihazlarını (GW Instek GOM-802 / GOM-805) RS-232 veya USB seri port üzerinden okuyup HTTPS ile ERPNext (`erpnextkta`) sistemine aktaran hafif Python köprü servisi.

## Mimari Özet

1. Operatör fırın üzerindeki 1–100 arası yaylı butonlara sırayla basar.
2. Köprü servisi yalnızca ERPNext `heartbeat` yanıtı `session_state == "listening"` döndürdüğünde cihazı ~10 Hz ile yoklar (`:READ?`).
3. `IDLE_OPEN (OL) → STABILIZING → WAIT_RELEASE (OL)` durum makinesi kararlı direnç değerini (medyan) yakalar ve buton bırakılana kadar ikinci kez kayıt üretmez.
4. Yakalanan ölçüm `idempotency_key` ile ERPNext'e gönderilir; anlık ağ kesintisinde yerel JSONL tamponuna (`spool`) alınıp tekrar denenir.

## Donanım ve Kablo Bağlantısı (GOM-802)

GOM-802 arka panelindeki **DB9 Erkek RS-232C** portu 3 telli **Null-Modem (çapraz)** bağlantı gerektirir (donanım el sıkışması kullanılmaz):

- **Dönüştürücü:** FTDI çipli USB → RS-232 (DB9 Erkek) kablo
- **Ara Kablo / Adaptör:** DB9 Dişi – DB9 Dişi **Null-Modem** (GW Instek GTL-232 standardı):
  - `Pin 2 (RxD)` ↔ `Pin 3 (TxD)`
  - `Pin 3 (TxD)` ↔ `Pin 2 (RxD)`
  - `Pin 5 (GND)` — `Pin 5 (GND)`

Cihaz ön panelinden `[SHIFT] + [GPIB/RS232]` tuşlarıyla RS-232 seçilip baud rate değeri `config.yaml` ile (varsayılan `9600`) eşleştirilmelidir.

## Kurulum

```bash
cd /home/frappe/kta-device-bridge
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

Raspberry Pi üzerinde GPIO buzzer/LED kullanılacaksa:

```bash
uv pip install --python .venv/bin/python -e ".[pi]"
```

## Kullanım

### 1. Kablo Gelince Canlı Cihaz Doğrulaması (`probe`)

Bilgisayara veya Raspberry Pi'ye FTDI + Null-Modem kablosu bağlandıktan sonra `*IDN?` ve canlı `:READ?` çıktılarını görmek için:

```bash
.venv/bin/kta-bridge probe --port /dev/ttyUSB0 --baud 9600 --count 10
```

### 2. Kablo/ERPNext Olmadan Simülasyon (`--simulate --dry-run`)

Cihaz ve ERPNext sunucusu olmadan tam durum makinesini interaktif test etmek için:

```bash
.venv/bin/kta-bridge run --simulate --dry-run --min-ohm 118 --max-ohm 126
```

### 3. Üretim Modu (ERPNext Bağlı)

```bash
cp config.example.yaml config.yaml
# config.yaml veya ortam değişkenlerini düzenleyin:
# KTA_BRIDGE_ERPNEXT_URL, KTA_BRIDGE_API_KEY, KTA_BRIDGE_API_SECRET
.venv/bin/kta-bridge run --config config.yaml
```

### Raspberry Pi `systemd` Servisi

```bash
sudo mkdir -p /etc/kta-bridge
sudo cp config.example.yaml /etc/kta-bridge/config.yaml
sudo cp deploy/kta-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now kta-bridge
```

## ERPNext HTTP Kontratı

- `POST /api/method/erpnextkta.kta_quality.api.instrument_bridge.heartbeat`
- `POST /api/method/erpnextkta.kta_quality.api.instrument_bridge.push_reading`

Her iki uç da `Authorization: token <api_key>:<api_secret>` başlığı ile çağrılır.

## Testler

```bash
.venv/bin/pytest -v
```
