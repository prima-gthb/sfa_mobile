# SFA Mobile

Custom Frappe app untuk Sales Force Automation distributor (mode TO dan Canvasser), dipasangkan dengan aplikasi Flutter.

- `app_name`: `sfa_mobile`
- Module: `SFA Mobile`
- `required_apps`: `erpnext`, `hrms`
- Core Frappe/ERPNext/HRMS tidak dimodifikasi.
- Site pengembangan: `kebun-sawit.localhost`

## Tahap 1 (selesai)

DocType baru (module `SFA Mobile`):

| DocType | Keterangan |
|---|---|
| `SFA Settings` | Single: pengaturan peta, kebijakan kunjungan, lokasi, sinkronisasi |
| `Route Plan` + child `Route Plan Stop` | Rencana rute mingguan (Senin–Minggu, assignment minggu 1–4) |
| `Store Visit` | Check-in/check-out outlet (GPS, akurasi, jarak, mock, foto, durasi, alasan tidak order) |
| `Outlet Request` | Pengajuan outlet baru (NOO) + approval Sales Manager |
| `Geo Tag Request` | Pengajuan/update koordinat outlet + approval |
| `Location Log` | Titik lokasi selama jam absensi (consent + retensi) |
| `Location Consent` | Persetujuan pelacakan lokasi (append-only) |
| `Sync Log` | Log sinkronisasi perangkat |

Custom Field fixture (`fixtures/custom_field.json`, prefix `custom_sfa_`, module `SFA Mobile`):
Customer (geo, frekuensi kunjungan, sales person, outlet request, foto dalam), Employee (`custom_sfa_user`, `custom_sfa_default_warehouse`), Employee Checkin (sales person, accuracy, mock), Warehouse (`custom_sfa_is_vehicle_warehouse`), Sales Order/Sales Invoice/Payment Entry (`custom_sfa_uuid`, `custom_sfa_store_visit`, `custom_sfa_sales_person`, `custom_sfa_client_created_at`), Stock Entry (`custom_sfa_uuid`, `custom_sfa_purpose`).

Fixture Role: `Canvasser`.

Setup hooks (`sfa_mobile/setup.py`):
- `after_install` → default `SFA Settings`
- `after_sync` / `after_migrate` → pastikan setting, role, dan Custom DocPerm sesuai matriks permission Tahap 0 (memakai Document API / Custom DocPerm, bukan SQL).

## API v1

Semua endpoint ber-`@frappe.whitelist()` di `sfa_mobile.api.v1.*`, wajib login, memeriksa role + scope objek, tanpa `ignore_permissions`.

| Modul | Method |
|---|---|
| Auth/config | `sfa_mobile.api.v1.auth.me`, `.app_config` |
| Absensi | `sfa_mobile.api.v1.attendance.status`, `.checkin`, `.checkout`, `.history` |
| Lokasi | `sfa_mobile.api.v1.location.consent_status`, `.give_consent`, `.push` |
| Outlet/NOO/Geo-tag | `sfa_mobile.api.v1.outlet.list_outlets`, `.outlet_detail`, `.nearby`, `.create_request`, `.request_list`, `.request_detail`, `.review_request`, `.create_geo_tag`, `.geo_tag_list`, `.geo_tag_detail`, `.review_geo_tag` |
| Rute | `sfa_mobile.api.v1.route.generate`, `.reorder`, `.publish`, `.plan_list`, `.plan_detail`, `.today` |
| Kunjungan | `sfa_mobile.api.v1.visit.checkin`, `.checkout`, `.list_visits`, `.detail` |
| Sinkron | `sfa_mobile.api.v1.sync.pull`, `.log`, `.logs` |

Cakupan data:
- Sales User / Canvasser: User Permission `Territory`, `Sales Person` (wajib; default-deny di API), `Warehouse` (untuk stok).
- Sales Manager: User Permission `Sales Person` pada node tim (tree; descendant otomatis).
- Sales Order/Sales Invoice/Payment Entry/Store Visit/Route Plan memakai field `sales_person` / `custom_sfa_sales_person` agar filter User Permission standar bekerja.

## Test

```bash
cd /home/prima-mahartanto/pilot/benches/dev-bench
bench --site kebun-sawit.localhost run-tests --app sfa_mobile --skip-before-tests
```

Redis bench (`sites/common_site_config.json`) harus aktif di port `13001` (cache) dan `11001` (queue).
Test mencakup: permission standar (Customer/Sales Order/Canvasser/Employee Checkin), NOO + approval/reject, geo-tag, cakupan wilayah & tim, generator rute nearest neighbor + frekuensi + reorder/publish/today, check-in/out kunjungan (radius, mock, idempotensi, imutabilitas, ownership), absensi Employee Checkin, consent & Location Log (window absensi, idempotensi), konfigurasi aman & sinkronisasi master.

## Tahap 2 (selesai) — dukungan aplikasi Flutter

- OAuth Client publik `sfa-mobile` dibuat/dijaga oleh `sfa_mobile/setup.py` → `ensure_oauth_client()` (dipanggil dari `after_sync`/`after_migrate`):
  - `token_endpoint_auth_method = None` (public client, tanpa client secret)
  - `grant_type = Authorization Code`, `response_type = Code`, `skip_authorization = 1`
  - PKCE S256 (divalidasi oleh core Frappe `frappe/oauth.py`)
  - `default_redirect_uri` dan `redirect_uris`: `sfa_mobile://oauth/callback`
  - `scopes = all`, `allowed_roles`: Sales User, Canvasser, Sales Manager, Accounts User, Stock User
  - Idempoten; rename ke `client_id = sfa-mobile` memakai `frappe.rename_doc(..., rebuild_search=False)` (Document API).
- Aplikasi Flutter ada di `/home/prima-mahartanto/development/sfa_mobile_app`.
- Test baru: `sfa_mobile/tests/test_oauth_setup.py` (konfigurasi klien, validasi redirect URI, idempotensi).

Total test backend Tahap 2: 29 test lulus.

## Tahap 3 (selesai) — cek stok, promo, Sales Order, sinkron offline

Helper baru: `sfa_mobile/utils/catalog.py` (gudang sesuai User Permission, stok `Bin`, harga/promo via
`erpnext.stock.get_item_details.get_item_details`, status limit piutang, warning stok/piutang).

API v1 baru:

| Modul | Method | Keterangan |
|---|---|---|
| Stok | `stock.search_items`, `stock.item_detail`, `stock.availability` | Cari nama/kode/barcode; stok per gudang sesuai User Permission `Warehouse`; `available = actual - reserved`; satuan & konversi; harga/promo dihitung server |
| Order | `order.create_draft`, `order.update_draft`, `order.list_orders`, `order.detail` | Draft Sales Order (uuid idempotent, harga/diskon dari server, warning stok kurang & limit piutang); scope Sales Person/Territory; update draft dengan cek konflik `modified` |
| Order | `order.submit`, `order.close` | Hanya Sales Manager; submit/close memakai Document API standar (workflow existing otomatis `Disetujui`, close via `update_status("Closed")`) |
| Order/Outlet | `order.credit_status`, `outlet.credit_status` | Limit, piutang, sisa, proyeksi, `credit_limit_action` |
| Sinkron | `sync.pull` (diperluas), `sync.push` (baru) | Pull: item + barcode/UOM, warehouse, snapshot stok, Pricing Rule aktif, order terbaru. Push: batch operasi idempoten (`sales_order`, `sales_order_update`, `visit_checkin`, `visit_checkout`, `geo_tag`, `outlet_request`) dengan hasil per operasi `success/exists/conflict/failed` dan savepoint per operasi |

Catatan permission:
- `Item` untuk `Sales Manager` diberi `read` lewat Custom DocPerm (setup.py) karena validasi standar Sales Order memanggil `get_item_details` saat submit (engine tetap core, tanpa ubah core).
- Endpoint stok wajib User Permission `Warehouse` (default-deny) dan hanya membaca `Bin` lewat `frappe.get_all`.
- Sales User tetap tanpa izin submit/cancel/amend/delete Sales Order; submit/close hanya Sales Manager dan dibatasi User Permission `Sales Person`.
- Harga, diskon, promo, dan total final selalu dihitung server; nilai `rate`/diskon dari klien diabaikan.
- SFA Settings: `stock_warning` (tampilkan warning stok), `credit_limit_action` (`Warn`/`Block`), `offline_stock_max_age_hours`, `max_sync_retries`.

Test Tahap 3: `sfa_mobile/tests/test_stock_order_sync.py` (11 test). Total test backend Tahap 3: 40 test lulus.

## Tahap 4 (selesai) — penagihan, supervisi, dashboard, laporan & workspace

Helper bersama: `sfa_mobile/utils/supervision.py` — satu layanan untuk API dan Script Report:
- Periode `today`/`week`/`month`/custom, scope tim lewat User Permission `Sales Person` (node grup di-expand ke leaf),
  atribusi transaksi `custom_sfa_sales_person` → fallback `Customer.custom_sfa_sales_person`.
- Target omset dari Sales Person `targets` (Target Detail + Monthly Distribution, prorata harian).
- Aktual omset = Sales Invoice submitted (`posting_date`) + porsi Sales Order submitted belum tertagih
  (`base_grand_total × (100 − per_billed)/100`), piutang dari Sales Invoice outstanding.
- Metrik call: Total Call (Store Visit Completed distinct customer+tanggal), Effective Call (ada SO/SI
  submitted tertaut visit), Additional Call (tidak ada di Route Plan Stop hari itu), Target Call (jumlah stop),
  Strike Rate = Effective/Total×100.
- Absensi ringkas (Employee Checkin), sinkron terakhir (Sync Log), lokasi terakhir & track hanya dalam
  consent + jendela absen masuk–pulang + retensi `location_retention_days`.
- Peringatan: `outside_radius`, `mock_location`, `gps_off`, `mock_attendance`, `stale_outlet`
  (frekuensi kunjungan 1x/minggu=7, 2x/minggu=4, 3x/minggu=2, 4x/minggu=1, 2x/bulan=15 hari).
- Dashboard pribadi (`dashboard.me`) dan laporan memakai layanan yang sama sehingga angka konsisten.

API v1 baru:

| Modul | Method | Keterangan |
|---|---|---|
| Penagihan | `billing.outstanding` | Faktur outstanding + status jatuh tempo/hari lewat; scope Sales User/Canvasser (Sales Person sendiri), Sales Manager (tim), Accounts User (perusahaan) |
| Penagihan | `billing.payment_modes` | Daftar Mode of Payment aktif + akun default perusahaan |
| Penagihan | `billing.payment_draft` | Payment Entry Draft (Receive, `paid_from` akun piutang faktur, `paid_to` akun mode pembayaran/default kas); UUID idempotent (`success/exists/conflict`), alokasi referensi tervalidasi, scope invoice; hanya Sales User/Canvasser/Accounts User (Sales Manager tidak membuat) |
| Penagihan | `billing.payment_draft_list`, `.payment_draft_detail` | Daftar/detail draft & submitted sesuai scope |
| Penagihan | `billing.submit_payment` | Konfirmasi pembayaran (submit Payment Entry) hanya `Accounts User`; idempoten `exists` bila sudah submit |
| Supervisi | `supervision.summary`, `.calls`, `.visits`, `.routes`, `.alerts`, `.team`, `.location` | Hanya `Sales Manager`; seluruh data dibatasi User Permission `Sales Person` tim sendiri. `location` memerlukan consent & retensi, jendela absen masuk–pulang, tanggal masa depan ditolak |
| Dashboard | `dashboard.me` | Ringkasan pribadi (metrik, tren, kunjungan/order terbaru, absensi, piutang); Sales Manager tanpa Sales Person mendapat agregat tim sesuai scope |
| Sinkron | `sync.push` | Tambah tipe operasi `payment_entry_draft` (antrean offline pembayaran) |

Laporan standar (Script Report, module `SFA Mobile`, diimpor lewat `bench migrate`):
- `SFA Sales Performance` — target vs capaian, call/strike rate, piutang per Sales Person (`report/sfa_sales_performance/`).
- `SFA Supervision Alerts` — daftar peringatan supervisi (`report/sfa_supervision_alerts/`).
- Workspace standar `SFA Mobile` (`workspace/sfa_mobile/sfa_mobile.json`) berisi kartu Laporan SFA,
  Transaksi SFA, dan Pengaturan SFA.
- Sidebar standar `SFA Mobile` (`sidebar/sfa_mobile/sfa_mobile.json`) dengan ikon lucide per item;
  app terdaftar di layar Apps lewat `add_to_apps_screen` dengan logo
  `public/images/sfa-mobile-logo.svg`.
- Kedua report memerlukan role `Sales Manager` (atau `System Manager`/Administrator) dan memakai
  `utils/supervision.py` yang sama dengan API.

Catatan permission Tahap 4 (lewat Custom DocPerm di `setup.py`, tanpa mengubah core):
- `Payment Entry` → `Sales User` (if_owner=1): read/write/create (submit tetap hanya Accounts User).
- `Sales Invoice` → `Sales User`: read. Diperlukan karena override HRMS `EmployeePaymentEntry`
  memanggil `frappe.has_permission("Sales Invoice", "read")` saat validasi Payment Entry; akses tetap
  dibatasi User Permission Territory/Sales Person dan API penagihan tetap memfilter scope eksplisit.
- `Accounts User` tetap memakai izin standar untuk membaca Sales Invoice dan submit Payment Entry.
- Stock User ditolak pada endpoint penagihan/supervisi/dashboard.

Test Tahap 4: `sfa_mobile/tests/test_billing_supervision.py` (11 test) — scope outstanding & jatuh tempo,
idempotensi/konflik draft pembayaran, penolakan role (Sales User tidak bisa submit, Sales Manager tidak
membuat draft, Stock User ditolak), submit Accounts User mengurangi outstanding faktur, push sinkron
`payment_entry_draft`, scope & metrik supervisi (target prorata, omset SO+SI, call/strike/additional),
rute rencana vs aktual, peringatan (luar radius/mock/GPS mati/mock absensi/outlet lama), consent &
retensi lokasi, dashboard pribadi, serta eksekusi kedua Script Report dengan angka sama dengan API.

Total test backend Tahap 4: **51 test lulus**.

## Tahap 5 (selesai) — canvasser, stok kendaraan, rekonsiliasi setoran

DocType baru (module `SFA Mobile`):
- `Canvass Session` — sesi canvasser harian: `uuid` unik, tanggal, sales person, employee, user, company,
  `vehicle_warehouse` (wajib gudang flag `custom_sfa_is_vehicle_warehouse`), status
  `Open/Closed/Reconciled/Cancelled`, waktu buka/tutup, kas awal, total invoiced/collected/returns,
  `cash_expected`, `deposited_amount`, `variance_amount`, stock entry muat/retur, catatan,
  reconciled_by/at, serta child `Canvass Deposit` (tanggal, mode pembayaran, nominal, referensi, Payment Entry).
  Validasi controller: hanya satu sesi Open per user per tanggal; jumlah deposit harus sama dengan
  `deposited_amount`; status Reconciled wajib waktu & user rekonsiliasi.
- `Canvass Deposit` — child table setoran sesi.

Custom Field fixture baru (module `SFA Mobile`, prefix `custom_sfa_`):
- `Sales Invoice`, `Payment Entry`, `Stock Entry`: `custom_sfa_canvass_session` (Link `Canvass Session`,
  read-only, no copy). Semua transaksi canvass wajib tertaut sesi.

Doc events baru (`events.py`, terdaftar di `hooks.py`; core tidak diubah):
- `Sales Invoice.before_validate` — menolak rate klien yang menyimpang dari harga server
  (dihitung lewat `get_item_details`; sebelum validasi inti).
- `Sales Invoice.validate` — invoice canvass wajib sesi `Open` milik user, `update_stock=1`, gudang
  header & semua item == gudang kendaraan sesi, validasi `return_against` untuk retur, sales person cocok.
- `Payment Entry.validate` — sesi harus `Open` untuk draft baru (atau belum Reconciled/Cancelled),
  tipe Receive Customer, referensi wajib Sales Invoice sesi dengan customer sama, sales person cocok.
- `Stock Entry.validate` — `Load` hanya saat sesi Open, `to_warehouse` == gudang kendaraan dan asal
  berbeda; `Return` hanya saat sesi Closed, `from_warehouse` == gudang kendaraan dan tujuan berbeda;
  company cocok.

Helper `sfa_mobile/utils/canvass.py`: lookup sesi/transaksi berdasarkan UUID, sesi Open milik user,
perhitungan total sesi (`total_invoiced`, `total_returns`, `total_collected`, `cash_collected`,
`cash_expected = opening_cash + cash_collected - total_returns`, `variance = cash_expected - deposited`
saat Closed/Reconciled), `apply_session_totals`, data sesi (stock entry muat/retur diturunkan dinamis
dari `custom_sfa_canvass_session` + `custom_sfa_purpose`), detail invoice/retur + pembayaran, daftar
item invoice (harga, promo barang gratis, cek stok tersedia gudang kendaraan, akun pendapatan & cost center),
validator doc_events.

API v1 baru (`sfa_mobile/api/v1/canvass.py`):

| Method | Keterangan |
|---|---|
| `canvass.vehicle_warehouses` | Daftar gudang sesuai User Permission `Warehouse` + penanda gudang kendaraan |
| `canvass.session_open` | Buka sesi (uuid idempotent `success/exists/conflict`), satu sesi Open per user/tanggal, hanya gudang kendaraan |
| `canvass.current`, `canvass.session_list`, `canvass.session_detail` | Sesi aktif, daftar & detail sesuai scope role |
| `canvass.session_close` | Tutup sesi canvasser (owner): simpan deposit, hitung total & selisih kas, status Closed |
| `canvass.session_reconcile` | Rekonsiliasi oleh `Accounts User`: sesi Closed, tanpa SI/PE draft, selisih kas nol, Bin gudang kendaraan nol → status Reconciled |
| `canvass.vehicle_stock` | Stok per item di gudang kendaraan (actual/available) |
| `canvass.invoice` | Sales Invoice canvass `update_stock=1` dari gudang kendaraan (hanya Canvasser, sesi Open miliknya, scope customer, harga server, cek stok, submit) |
| `canvass.create_return` | Sales Invoice retur (`is_return=1`, `return_against`, qty negatif, rate dari faktur asal, validasi sisa qty) |
| `canvass.payment` | Payment Entry Draft via `billing.payment_draft` dengan `canvass_session`; draft dapat dikonfirmasi `Accounts User` lewat `billing.submit_payment` |
| `canvass.invoice_detail`, `canvass.history` | Detail nota (item + pembayaran) dan riwayat sesi + nota canvasser |
| `canvass.stock_load`, `canvass.stock_return` | Stock Entry Material Transfer oleh `Stock User`: muat dari gudang utama ke gudang kendaraan (sesi Open), retur dari gudang kendaraan ke gudang utama (sesi Closed); satu muat & satu retur per sesi; validasi User Permission gudang & stok |

`billing.payment_draft` menerima parameter opsional `canvass_session`; `sync.push` menerima tipe operasi
baru `canvass_invoice`, `canvass_return`, `canvass_payment` (idempotent per UUID, hasil
`success/exists/conflict/failed`).

Catatan permission Tahap 5 (diatur lewat DocType permission & Custom DocPerm di `setup.py`):
- `Canvasser`: Sales Invoice r/w/c/submit (tanpa cancel/amend), Payment Entry r/w/c (submit hanya
  `Accounts User`), Employee Checkin if_owner, `Canvass Session` r/w/c; seluruh akses dibatasi User
  Permission `Sales Person`/`Territory`/`Warehouse`.
- `Sales Manager`: baca `Canvass Session`, invoice canvass tim; tidak membuat invoice canvass.
- `Accounts User`: baca/tulis `Canvass Session` untuk rekonsiliasi & konfirmasi pembayaran.
- `Stock User`: baca `Canvass Session` + endpoint lihat gudang kendaraan; hanya boleh muat/retur Stock Entry.
- Semua penulisan data lewat Document API (tanpa SQL tulis langsung, tanpa `ignore_permissions` untuk aksi pengguna);
  harga, diskon, promo, total, stok, dan selisih kas dihitung server.

Test Tahap 5: `sfa_mobile/tests/test_canvass.py` (6 test) — buka/tutup sesi idempotent + konflik + scope,
mutasi stok kendaraan & guard Stock Entry langsung, invoice canvass (harga server, cek stok, guard direct
Document API), pembayaran/konfirmasi/tutup/rekonsiliasi + selisih kas ditolak, retur + total + over-return
ditolak, push sinkron ketiga tipe + riwayat/detail/stok kendaraan.

Total test backend Tahap 5: **57 test lulus**.

## Tahap 6 (selesai) — uji update dan `bench migrate` di staging

Staging dedicated: site `sfa-staging.localhost` pada bench `dev-bench` (Frappe 16.67.1, ERPNext 16.64.1,
HRMS 16.62.0, ERPNext setup `Prima Plantation` / IDR). Skenario update diuji dari commit awal aplikasi
(`e2bb5b9`) yang dipasang pada staging, lalu kode Tahap 1–5 dipulihkan dan `bench migrate` dijalankan:

- `install-app sfa_mobile` versi awal (belum ada DocType/API/fixture) → update ke kode Tahap 5 →
  `bench migrate` berhasil membuat 11 DocType module `SFA Mobile` (termasuk `Canvass Session` dan
  `Canvass Deposit`), 32 Custom Field fixture, 2 Script Report, Workspace `SFA Mobile`, role
  `Canvasser`, Custom DocPerm, OAuth Client `sfa-mobile`, dan nilai awal `SFA Settings`.
- `bench migrate` dijalankan berulang (idempotent) tanpa error; `after_migrate` aman diulang.
- Seluruh 57 test backend lulus pada staging **setelah update**, dan seluruh 57 test tetap lulus pada
  site pengembangan `kebun-sawit.localhost`.

Perbaikan portabilitas hasil uji staging (tanpa mengubah core):
- `utils/context.py`: helper `existing_fields(doctype, fields)` memfilter field berdasarkan kolom tabel
  dan meta DocType. Dipakai `api/v1/order.py` (list/detail/`_order_data`) dan `utils/supervision.py`
  (recent orders dashboard) sehingga `workflow_state` hanya dikueri bila kolomnya ada. Site dengan
  Workflow Sales Order existing (seperti `kebun-sawit.localhost`) tetap menampilkan `Draf`/`Disetujui`;
  site ERPNext bersih tanpa Workflow tetap berfungsi (`doc.submit()` standar, tanpa error kolom).
- `update_draft` memakai `doc.get("workflow_state")` sehingga aman tanpa Workflow.
- Test dibuat mandiri terhadap site bersih: `SFATestCase` membuat item dasar dengan fallback Item Group
  (`Sparepart` → leaf group pertama), `SFAStage3TestCase` memakai `cls.item_group`, dan test permissions/
  pull tidak lagi bergantung pada Item existing di site.

Catatan staging:
- ERPNext pada site baru membutuhkan setup wizard (Company, Fiscal Year, akun default) sebelum test;
  bahasa site juga perlu diisi (`System Settings.language = en`) agar validasi Jinja/Email Template core
  tidak gagal saat setup.
- Data uji tidak tertinggal di staging maupun dev (`Canvass Session`, `Store Visit`, `Sync Log`,
  `Location Log`, Customer/Item `_Test SFA` = 0); `SFA Settings` staging diset `IDR`, `OSM`, retry 5.
- Core `frappe`, `erpnext`, `hrms` tetap bersih (`git status --porcelain` kosong).

## Tahap 1 (selesai) — keamanan data antrean

- `api/v1/sync.py`: setiap operasi `sync.push` wajib membawa metadata `owner_user` + `owner_server`;
  server menolak operasi tanpa metadata dan operasi yang `owner_user`-nya bukan `frappe.session.user`
  sebelum savepoint/operasi dijalankan. Pemeriksaan kepemilikan dokumen (sales person/canvasser/user)
  di setiap endpoint tetap berlaku. Tidak ada DocType/custom field baru.
- Test: `test_stock_order_sync.TestSyncPushPull.test_push_rejects_missing_or_foreign_owner` menambah
  cakupan validasi pemilik; fixture operasi di `test_stock_order_sync`, `test_canvass`, dan
  `test_billing_supervision` diperbarui dengan metadata pemilik.
- Validasi: modul `test_stock_order_sync` (16), `test_canvass` (7), `test_billing_supervision` (11)
  lulus pada site dev `site1.localhost` (34 test).

## Tahap 3 (selesai) — dukungan mode offline

Custom Field fixture baru (module `SFA Mobile`):
- `Employee Checkin.custom_sfa_uuid` (Data, read-only, no copy) — UUID operasi absensi offline.
  Alasan custom field diperlukan: `Employee Checkin` standar HRMS tidak memiliki kunci idempotensi
  UUID; kombinasi `employee + time + log_type` (validasi duplikat HRMS) bisa berubah bila retry
  offline sedikit berbeda atau jam perangkat terkoreksi, dan tidak dapat membedakan operasi retry
  dari absensi baru. Field UUID adalah pilihan konfigurasi minimal (custom field fixture) sebelum
  membuat DocType baru; tidak ada DocType baru pada tahap ini.

Perubahan API/hook:
- `attendance.checkin` / `attendance.checkout`: menerima parameter `uuid` dan memakai `device_time`
  perangkat (`parse_client_datetime(device_time)`) sebagai waktu absensi; server memeriksa
  `custom_sfa_uuid` lebih dulu sehingga retry mengembalikan `exists` tanpa membuat log ganda, dan
  menolak UUID milik employee lain. `doc.flags.ignore_permlevel_for_fields = ["time"]` dipakai agar
  field `time` (permlevel 1 HRMS) tidak di-reset ke `Now` untuk user SFA; nilai waktu tetap dihitung
  server dari `device_time` yang dikirim endpoint. `status`, `history`, dan respons checkin/checkout
  menyertakan `custom_sfa_uuid`.
- `events.employee_checkin_before_insert`: tidak lagi menimpa `doc.time` bila sudah diisi server
  dari `device_time`.
- `sync.push`: menerima tipe operasi `attendance_checkin` dan `attendance_checkout` (memanggil
  endpoint absensi yang sama, validasi pemilik `owner_user`/`owner_server` tetap berlaku).
- `order._validate_store_visit`, `billing._validate_store_visit`, dan `canvass.invoice` menerima
  referensi `store_visit` berupa nama `Store Visit` atau UUID kunjungan (fallback lookup UUID),
  melengkapi pemetaan lokal → server di klien. Harga, stok, promo, dan limit tetap dihitung server.

Test backend baru/diperbarui:
- `test_attendance_location_sync.py`: `test_attendance_offline_uuid_device_time_and_idempotency`
  (waktu perangkat tersimpan, retry UUID `exists`, UUID milik user lain ditolak, tepat satu log per
  UUID) dan `test_push_attendance_operations_with_device_time` (`sync.push` dua operasi absensi +
  replay `exists`).
- `test_stock_order_sync.py`: order dengan `store_visit` UUID kunjungan dipetakan ke nama `Store
  Visit` server.

Validasi Tahap 3: seluruh **65 test backend `sfa_mobile` lulus** (modul attendance/location/sync,
billing/supervision, canvass, oauth setup, outlet, permissions, route, stock/order/sync, visit);
`bench migrate` pada site dev berhasil membuat `Employee Checkin.custom_sfa_uuid`. Core `frappe`,
`erpnext`, dan `hrms` tidak diubah.

## Tahap 4 (selesai) — Sales Order: edit draft, workflow, catatan, PDF, check-out otomatis

Konfigurasi & custom baru (disiapkan via `setup.py` pada `bench migrate`, bukan source core):
- **Workflow** `SFA Sales Order Approval` untuk DocType `Sales Order` (`is_active=1`,
  `workflow_state_field=workflow_state`, tanpa email alert):
  - State: `Draf` (docstatus 0, allow_edit Sales User), `Menunggu Persetujuan` (docstatus 0,
    allow_edit Sales Manager), `Disetujui` (docstatus 1, allow_edit Sales Manager), `Ditolak`
    (docstatus 0, allow_edit Sales User).
  - Transisi: `Ajukan` Draf → Menunggu Persetujuan (Sales User & Canvasser,
    `allow_self_approval=1` agar pembuat dapat mengajukan), `Setujui`/`Tolak` Menunggu
    Persetujuan → Disetujui/Ditolak (Sales Manager, tanpa self approval), `Perbaiki` Ditolak →
    Draf (Sales User & Canvasser).
  - State/action master (`Workflow State`, `Workflow Action Master`) dibuat bila belum ada.
- **Custom Field** `Sales Order.workflow_state` — dibuat otomatis oleh mekanisme standar Frappe
  Workflow (hidden, allow_on_submit, `no_copy` dari Workflow). Alasan: Frappe Workflow
  membutuhkan field state pada DocType; ERPNext tidak menyediakan field ini tanpa Workflow.
  Tidak ada DocType atau custom field tambahan lain; catatan memakai **Comment** standar dan PDF
  memakai Print Format standar.

Perubahan API/hook:
- `order.create_draft`/`order.update_draft` menerima `comment` (disimpan sebagai Comment standar
  `reference_doctype="Sales Order"`), `update_draft` membandingkan `modified` dengan `get_datetime`
  agar format timestamp klien stabil. `update_draft` hanya mengizinkan status workflow `Draf`/
  `Ditolak` dan docstatus 0; `Menunggu Persetujuan`/`Disetujui` ditolak.
- `order.workflow_action(name, action)` menerapkan transisi Frappe Workflow berdasarkan peran
  user yang login dan scope Sales Person/User Permission; mengembalikan data order + `comments`
  + `actions` + `editable`. `order.detail` juga mengembalikan `comments`, `actions`, `editable`.
- `order.submit(name)` (Sales Manager) kini menyetujui lewat transisi workflow `Setujui`
  (menolak bila order belum diajukan); jika tidak ada Workflow aktif tetap memakai submit standar.
- `order.print_pdf(name, print_format=None)` merender Print Format standar Sales Order via
  `frappe.get_print(as_pdf=True)` memakai izin baca + izin print, menyimpan file PDF privat
  (File) dan mengembalikan `file_url`, `file_name`, `print_format`; scope Sales Person/User
  Permission tetap berlaku.
- `visit.checkout` mengisi `sales_order` dan `has_order=1` secara otomatis dari Sales Order yang
  tertaut kunjungan (`custom_sfa_store_visit`) bila `sales_order` tidak dikirim, dengan validasi
  kepemilikan Sales Person dan customer; parameter `sales_order` yang dikirim juga divalidasi.
- `sync.push` tetap memakai endpoint order yang sama sehingga operasi `sales_order`/`sales_order_update`
  offline ikut membawa `delivery_date` dan `comment`.

Test backend baru (`sfa_mobile/tests/test_stock_order_sync.py`, total 19 test di modul):
- `test_workflow_edit_comment_and_reject_flow` — buat draft + komentar, edit delivery_date/items
  + komentar, Ajukan, tolak edit/approve oleh salesman, Tolak oleh manager, Perbaiki, edit ulang.
- `test_print_pdf_and_scope` — PDF standar dihasilkan (bytes diawali `%PDF`) dan sales lain
  ditolak.
- `test_visit_checkout_fills_sales_order_automatically` — check-out menautkan Sales Order
  kunjungan dan mengisi `has_order=1`.
- `test_scope_submit_close_flow` diperbarui mengikuti alur Ajukan lalu submit oleh Sales Manager.

Validasi Tahap 4: seluruh **68 test backend `sfa_mobile` lulus** (9 modul); `bench migrate` site
dev membuat Workflow + custom field; core `frappe`/`erpnext`/`hrms` tetap bersih.

## Tahap 5 (selesai) — riwayat outlet dan pembersihan produk nonaktif

Tidak ada DocType, custom field, atau konfigurasi baru; promo dan target tetap memakai fitur
standar ERPNext yang sudah terpasang.

- `outlet.history(customer, limit=25)` — riwayat per outlet dari **Sales Order** dan **Sales
  Invoice** non-cancelled (`docstatus < 2`), urut terbaru, dengan scope:
  - Sales User/Canvasser: customer harus dalam Territory User Permission (`check_customer_scope`),
    order difilter `custom_sfa_sales_person` milik sales tersebut; invoice difilter sales person
    yang sama, ditambah invoice tanpa `custom_sfa_sales_person` bila outlet milik sales tersebut
    (atribusi fallback sama dengan laporan supervisi).
  - Sales Manager: customer harus dapat dibaca (User Permission Sales Person) dan order/invoice
    dibatasi Sales Person dalam timnya.
  - Administrator: semua data outlet. Kolom `workflow_state`/custom field difilter dengan
    `existing_fields` agar aman pada site tanpa field workflow.
- `sync.pull` menambahkan field `inactive_item_codes` berisi kode Item yang `disabled = 1` atau
  `is_sales_item = 0` agar klien dapat menghapus item tersebut dari cache katalog dan cache
  penawaran; `items` tetap menyertakan item penjualan dengan flag `disabled` untuk pemberitahuan
  deaktivasi.
- Cek stok (`stock.search_items`/`stock.item_detail`) tetap memakai filter standar
  `is_sales_item = 1` + `disabled = 0` secara default (`active_only=1`); pengujian promo Pricing
  Rule dan target Sales Person sudah ada di test suite (`test_promo_and_uom_conversion`,
  `test_pull_includes_stock_promo_and_orders`, `test_supervision_summary_metrics`).
- Retur salesman (`Sales Invoice is_return`, draft) belum diimplementasikan sesuai instruksi.

Test backend baru/diperbarui:
- `test_billing_supervision.py::test_outlet_history_orders_and_invoices` — order & faktur outlet
  terlihat untuk sales pemilik, ditolak untuk sales lain, terlihat Sales Manager sesuai tim.
- `test_stock_order_sync.py::test_pull_includes_disabled_items_including_incremental` —
  memastikan `inactive_item_codes` memuat item yang dinonaktifkan pada pull penuh maupun
  incremental.

Validasi Tahap 5: **69 test backend `sfa_mobile` lulus** (9 modul); core `frappe`/`erpnext`/`hrms`
tetap bersih.

## Tahap 6 rilis — kebijakan HTTPS dan tab Lokasi via setting

Tidak ada DocType, custom field, atau API baru.

- **Default `location_tracking_enabled` = 0** (`setup.py` dan `sfa_settings.json`). Tab **Lokasi**
  pada aplikasi Flutter (`SupervisionScreen`) hanya dirender bila setting ini aktif; nilai default
  mati karena tracking latar belakang (`location.push`/`give_consent`) belum diimplementasikan di
  aplikasi. Admin dapat menyalakan kembali lewat **SFA Settings → Location Tracking Enabled**.
  Site lama yang sudah menyimpan nilai `1` tidak diubah otomatis oleh `ensure_settings`; set
  manual ke `0` bila tab Lokasi ingin disembunyikan.
- Kebijakan HTTPS/cleartext release ada di repo Flutter (`AndroidManifest.xml`,
  `network_security_config.xml`, `Info.plist`, serta validasi URL di Dart); tidak ada perubahan
  pada core Frappe/ERPNext/HRMS.

Validasi Tahap 6: **69 test backend `sfa_mobile` lulus**; core `frappe`/`erpnext`/`hrms` tetap bersih.

## Pengerasan anti-fraud — Tahap 1 (selesai): kas canvass, Canvass Session, Store Visit

Tidak ada DocType, custom field, Workflow, atau fixture baru. Semua kontrol ditanam di server
(DocType controller + API + hook) dan tetap berlaku untuk REST API bawaan (`frappe.client`).

Perubahan server:
- `utils/context.py`: helper internal `sfa_server_action(scope, action)` memasang flag sementara
  `frappe.flags.sfa_<scope>_action` hanya dari endpoint server. Client REST tidak dapat mengisi flag
  ini, sehingga mutasi langsung lewat Document API/REST dapat ditolak.
- `utils/canvass.py`:
  - `compute_session_totals` menghitung Payment Entry `Receive`/`Pay` berdasarkan `payment_type`
    dan akun kas (`base_paid_amount`/`base_received_amount`). `Pay` mengurangi `cash_collected`;
    `cash_expected = opening_cash + cash_collected`. **Retur nota kredit tidak lagi mengurangi kas**;
    retur hanya mengurangi piutang (`total_returns`).
  - `validate_canvass_payment_entry`: Payment Entry canvass harus `Receive`/`Pay` dari Customer;
    `Receive` ditolak untuk Sales Invoice retur; `Pay` hanya boleh merujuk Sales Invoice retur
    milik sesi/customer yang sama. Jadi kas hanya turun bila ada pengembalian uang nyata.
- `doctype/canvass_session/canvass_session.py`: `before_insert` hanya mengizinkan sesi `Open`
  lewat aksi server `open`; `validate` membedakan insert/update, mengunci field identitas sesi
  (`OPEN_LOCKED_FIELDS`), membatasi transisi Open → Closed (`close`, Canvasser pemilik) dan
  Closed → Reconciled (`reconcile`, Accounts User), serta menolak pembuat sesi merekonsiliasi
  sesinya sendiri. `deposited_amount`/`deposits` tidak boleh berubah saat rekonsiliasi.
- `api/v1/canvass.py`: `session_open`/`session_close`/`session_reconcile` dibungkus
  `sfa_server_action(...)`; `session_reconcile` menolak user yang sama dengan pembuat sesi.
- `doctype/store_visit/store_visit.py`: Store Visit hanya dapat dibuat/diubah lewat server
  (`checkin`/`checkout`); `before_insert` memaksa status `Checked In`, waktu check-in server,
  user/sales person/employee dari konteks login, serta mengosongkan field check-out/outcome.
  `validate` menolak insert/update langsung dan seluruh `IMMUTABLE_FIELDS` (identitas, waktu,
  koordinat, foto, jarak, device, mock/GPS) terkunci. Check-out memvalidasi outcome:
  `has_order` wajib didukung Sales Order yang tertaut ke kunjungan ini (customer/sales person/
  docstatus cocok); tanpa order, `no_order_reason` mengikuti setting. Sales Invoice tertaut
  divalidasi customer/sales person/docstatus.
- `api/v1/visit.py`: `checkin`/`checkout` dibungkus flag aksi server; check-out menurunkan outcome
  dari Sales Order tertaut (`custom_sfa_store_visit`) dan menolak `has_order=1` tanpa Sales Order
  tertaut. `has_order`, `sales_order`, `no_order_reason/notes` diisi server; klien tidak dapat
  mengubah hasil kunjungan lewat payload.
- `tests/test_billing_supervision.py`: fixture `_make_visit` memakai aksi internal `fixture`
  agar data uji lama tetap dapat disiapkan (tidak dapat dipanggil lewat REST).

Test baru/diperbarui:
- `test_canvass.py`: `test_return_totals_and_stock` diperbarui (nota kredit 10.000 tidak mengurangi
  kas; kas tetap 50.000, setoran 50.000). `test_refund_pay_payment_entry_reduces_cash_only_with_real_refund`
  — Payment Entry `Pay` nyata (dari `get_payment_entry` atas Sales Invoice retur) menurunkan kas
  menjadi 40.000; `Pay` atas invoice biasa ditolak; `Receive` atas nota kredit ditolak; API payment
  canvass tidak menerima invoice retur. `test_session_direct_rest_mutations_blocked` — insert
  langsung, `frappe.client.set_value` (status/kas), `doc.save()` langsung, dan Canvasser/Accounts
  yang mencoba menutup sesi lewat API ditolak; pembuat sesi yang punya role Accounts User tetap
  ditolak saat merekonsiliasi sendiri. Test positif: open/close/reconcile dengan role yang benar
  tetap lulus (`test_payment_close_reconcile_and_cash_match`, `test_session_open...`).
- `test_visit_api.py`: `test_direct_store_visit_mutations_blocked` — insert langsung berstatus
  `Completed` ditolak, `set_value` status/has_order dan `doc.save()` langsung ditolak.
  `test_checkout_outcome_is_server_derived` — `has_order=1` tanpa Sales Order ditolak; Sales Order
  tertaut mengisi `has_order=1`/`sales_order` otomatis; Sales Order milik kunjungan lain ditolak.
  Test positif check-in/check-out normal tetap lulus.

Validasi Tahap 7: seluruh **73 test backend `sfa_mobile` lulus** (9 modul, termasuk 9 test canvass
dan 7 test visit). `flutter analyze` bersih; **116 test Flutter lulus** (tanpa perubahan kode Flutter
pada tahap ini).

`bench migrate`: tidak ada perubahan DocType JSON, custom field, fixture, atau schema, sehingga
tidak ada migrasi data yang diperlukan. Jalankan `bench --site <site> migrate` bila ingin memastikan
hook/controller terbaru termuat (aman, idempotent; tidak membuat dokumen baru).

Rollback: `git revert <commit-tahap-fraud-1>` lalu restart proses web/worker sesuai prosedur site; tidak
ada data yang perlu dikembalikan karena tidak ada migrasi schema/data. Antrean offline lama tetap
tersimpan di perangkat; setelah rollback perilaku lama kembali (termasuk bug kas retur yang dikunci
test lama), jadi rollback sebaiknya hanya untuk darurat.

## Pengerasan anti-fraud — Tahap 2 (selesai): kesiapan lapangan

Prinsip: approval, supervisi, rekonsiliasi, dan master data hanya di Desk Frappe; kontrol ditegakkan
di server termasuk untuk REST API bawaan; antrean offline pengguna tidak dihapus.

DocType baru:
- **`SFA Device`** (`doctype/sfa_device/`) — mengapa DocType baru: tidak ada padanan native ERPNext/HRMS
  untuk binding satu pengguna ke satu perangkat HP beserta persetujuan penggantian oleh admin.
  Field: `user` (Link User), `device_id`, `status` (`Pending/Active/Revoked/Rejected`), `platform`,
  `app_version`, `first_seen_at`, `last_seen_at`, `approved_by`, `approved_at`, `revoked_at`,
  `user_agent`, `notes`. Hanya role `System Manager` yang dapat membaca/menulis (Sales User tidak
  dapat menyetujui perangkatnya sendiri lewat REST). Tombol Desk **Setujui Perangkat** dan
  **Cabut Perangkat** ada di `sfa_device.js`; link tersedia di Workspace dan Sidebar `SFA Mobile`.
  Perangkat pertama user otomatis `Active` (tanpa mencabut token). Perangkat lain untuk user yang
  sudah terdaftar dibuat `Pending` lalu request ditolak `PermissionError`; setelah admin menyetujui
  (`status=Active`), controller mencabut binding aktif lain dan seluruh OAuth Bearer Token client
  `sfa-mobile` milik user. Mencabut perangkat (`Revoked`) juga mencabut token mobile user. Pengguna
  harus login ulang pada perangkat yang disetujui.

Field/konfigurasi baru:
- `SFA Settings.min_app_version` (default `1.0.0`), diekspos lewat `auth.app_config` untuk info
  aplikasi. Nilai kosong menonaktifkan pemeriksaan versi; nilai terisi menolak request mobile yang
  versinya lebih lama dengan `ValidationError`.
- Default `SFA Settings.location_tracking_enabled` diubah menjadi `1` untuk instalasi baru
  (`setup.py` dan `sfa_settings.json`), karena pelacakan lokasi Flutter kini tersedia dan hanya aktif
  antara absen masuk dan pulang. Site lama tidak ditimpa otomatis oleh `ensure_settings`; set manual
  di Desk sesuai kebijakan.

Auth hook (`sfa_mobile/hooks.py` → `auth_hooks = ["sfa_mobile.utils.security.validate_sfa_mobile_request"]`):
- Hanya berlaku untuk request `/api/` dengan Bearer token OAuth client `sfa-mobile` milik user
  ber-role SFA (bukan Guest/Administrator). Request Desk memakai sesi biasa tidak terpengaruh.
- **Endpoint khusus Desk ditolak** untuk mobile: seluruh `sfa_mobile.api.v1.supervision.*`,
  `outlet.review_request`, `outlet.review_geo_tag`, `billing.submit_payment`,
  `canvass.session_reconcile`, `order.submit`, `order.close`. `api/v1/supervision.py` tidak lagi
  memiliki `@frappe.whitelist()` (fungsi tetap untuk laporan internal/Desk); `order.workflow_action`
  menolak `Setujui`/`Tolak` dari mobile dan `order._workflow_actions` menyembunyikannya dari respons
  mobile.
- **REST umum diblokir untuk mobile** (`utils/security.py::is_mobile_generic_rest_path`): mutasi
  `/api/resource/*`, `/api/resource/*/*`, `/api/v1/resource/*`, `/api/v2/document/*` (POST/PUT/PATCH/
  DELETE), akses `/method/` atau `/copy` pada resource/document, method `frappe.*` (kecuali
  `frappe.integrations.oauth2.*` dan `frappe.ping`), `run_doc_method`, dan `/api/v2/mcp`. Endpoint
  `upload_file` dan API operasional `sfa_mobile.api.v1.*` tetap diizinkan. Pembacaan REST (GET)
  tetap mengikuti izin Frappe. Dengan ini kontrol Tahap 1/2 tidak dapat dilewati lewat REST umum.
- **Versi minimum**: header `X-SFA-App-Version` wajib dan harus >= `min_app_version`; header kosong/
  hilang dianggap terlalu lama. Header opsional `X-SFA-Platform` disimpan ke binding.
- **Device binding**: header `X-SFA-Device-Id` wajib (maks 140 karakter); binding harus `Active`,
  `Pending`/`Revoked` ditolak `PermissionError` (pesan mengarahkan ke admin Desk). `last_seen_at`,
  `app_version`, `platform` diperbarui saat request valid. Pengajuan `Pending` di-commit sebelum
  throw pada request nyata agar tidak hilang oleh rollback error HTTP (di test memakai
  `frappe.flags.in_test`).
- `revoke_mobile_tokens(user)` mengubah status OAuth Bearer Token client `sfa-mobile` milik user
  menjadi `Revoked`.

Diagnostik crash/error tanpa data sensitif:
- `utils/diagnostics.py` membersihkan HTML, menyensor `Bearer`/token/password/secret/api key,
  email, dan nomor telepon, memotong panjang teks, lalu menyimpan ke standar **Error Log** dengan
  `method = "SFA Mobile Client Error"` (tanpa `form_dict`/payload request).
- Endpoint `sfa_mobile.api.v1.diagnostics.log_client_error(message, stack, context)` (role SFA).
  `sync.push` menerima operasi `location_point`/`location.point` (memakai `location.push`, UUID
  idempotent, titik di luar jendela absensi gagal per operasi tanpa membatalkan operasi lain).

Test backend baru (`sfa_mobile/tests/test_field_readiness.py`, 7 test):
- Positif: device pertama auto-active; perangkat sama memperbarui versi; admin menyetujui penggantian;
  token baru pada perangkat disetujui berfungsi; request mobile operasional dan GET REST/`upload_file`/
  OAuth revoke diizinkan; `sync.push` titik lokasi valid tersimpan dan replay `exists`; error log
  tersanitasi; `auth.app_config` memuat `min_app_version`.
- Negatif: perangkat kedua `Pending` ditolak; perangkat `Revoked` ditolak; versi lebih lama atau header
  versi/device hilang ditolak; token lama dan token baru dicabut saat penggantian; seluruh path
  supervisi/review/submit/rekonsiliasi ditolak untuk mobile; `supervision.*` tidak terdaftar
  whitelist; mutasi REST umum (`POST/PUT/PATCH/DELETE` `/api/resource`, `PUT/PATCH` `/api/v2/document`,
  `/method/submit`, `/copy`, `frappe.client.set_value`, `frappe.model.workflow.apply_workflow`,
  `frappe.desk.form.save.savedocs`, `run_doc_method`, `/api/v2/mcp`) ditolak `PermissionError`, tanpa
  memicu perubahan data; titik lokasi di luar jendela absensi ditolak.

`bench migrate`:
1. Backup site (`bench --site <site> backup --with-files`) sebelum deploy.
2. Deploy kode lalu `bench --site <site> migrate` — membuat DocType `SFA Device`, field
   `min_app_version` dan default setting, serta link Workspace/Sidebar. `after_migrate`/
   `after_sync` idempotent.
3. `bench --site <site> clear-cache` lalu restart proses web/worker/RQ (`bench restart` sesuai
   prosedur site). Deploy Flutter 1.0.0+ bersama server; aplikasi lama tidak mengirim header
   device/versi sehingga ditolak. Periksa `SFA Settings.min_app_version` dan
   `location_tracking_enabled`; site lama yang ingin mematikan pelacakan set manual `0`.
4. Ingatkan pengguna login ulang bila perangkatnya diganti/dicabut admin.

Rollback:
- Deploy sebelumnya + `git revert <commit-tahap-fraud-2>`; jalankan `bench --site <site> migrate`
  (field/doctype baru tidak dipakai kode lama; bila perlu hapus dokumen `SFA Device` dan DocType
  lewat Desk sebelum revert, lalu `bench --site <site> migrate`). Restart web/worker.
- Token OAuth yang sudah dicabut tetap `Revoked` (aman); pengguna login ulang. Antrean offline di HP
  tidak terhapus oleh rollback server. Rollback server saja membuat aplikasi Tahap 2 ditolak hanya
  bila endpoint lama berbeda; rollback Flutter harus disertai penghapusan data aplikasi karena
  database lokal terenkripsi SQLCipher dengan kunci di secure storage (bila perlu downgrade, backup
  antrean melalui fitur sinkron sebelum rollback).

## Pengerasan anti-fraud — Tahap 3 (selesai): toko dan kunjungan

Prinsip tetap: approval/review hanya di Desk Frappe, kontrol ditegakkan di server (termasuk REST/Document API),
dan antrean offline di perangkat tidak dihapus. Tidak ada DocType baru pada tahap ini; audit trail
memakai field pada DocType SFA yang sudah ada dan satu Script Report baru.

Konfigurasi baru `SFA Settings` (default via `setup.py` dan DocType JSON):
- `outlet_duplicate_radius_meters` (default `50`) — radius koordinat deteksi duplikat pengajuan outlet.
- `outlet_name_similarity_percent` (default `85`) — batas kemiripan nama (SequenceMatcher, dinormalisasi).
- `device_time_skew_minutes` (default `10`) — batas selisih waktu perangkat vs server untuk flag review.
- `late_sync_minutes` (default `30`) — batas keterlambatan sinkron (`waktu server - waktu perangkat`).

Field baru pada DocType SFA (tidak ada padanan native ERPNext/HRMS untuk jejak perangkat dan review lapangan):
- `Outlet Request` dan `Geo Tag Request`: `device_id`, `app_version`, `device_time`, `server_time`,
  `device_time_skew_seconds`, `time_skew_flagged`, `late_sync`, `is_mock_location`, `review_required`,
  `review_reasons` (semua read-only; diisi server).
- `Store Visit`: `checkin_time_skew_seconds`, `checkin_time_skew_flagged`, `checkin_late_sync`,
  `checkout_time_skew_seconds`, `checkout_time_skew_flagged`, `checkout_late_sync`, `review_required`,
  `review_reasons` (semua read-only; diisi server).

Helper baru `sfa_mobile/utils/field_guard.py`:
- **Duplikat outlet** (`ensure_no_outlet_duplicate`): memeriksa `Customer` (nama, `mobile_no`, koordinat) dan
  `Outlet Request` berstatus `Pending` (nama, phone, koordinat); nomor HP dinormalisasi (`+62`/`62` → `0`),
  nama dinormalisasi lowercase alfanumerik + kemiripan/contain, koordinat dengan haversine radius. Dipanggil saat
  `create_request` dan dicek ulang saat `review_request` menyetujui (bukan untuk replay UUID yang mengembalikan
  `exists`).
- **Foto privat baru milik user** (`validate_photo`): foto harus `/private/files/`, ada sebagai dokumen `File`,
  `is_private = 1`, `owner = frappe.session.user`, belum dilampirkan ke dokumen lain, dan `file_url` belum dipakai
  di `Outlet Request.photo/photo_inside`, `Geo Tag Request.photo`, `Store Visit.checkin_photo/checkout_photo`,
  maupun `Customer.image/custom_sfa_photo_inside`. Foto `Outlet Request` wajib (tidak bergantung `require_photo`);
  `photo_inside` tidak boleh sama dengan `photo`; foto check-out tidak boleh sama dengan foto check-in.
- **Akurasi GPS minimum** (`validate_gps_accuracy`): `min_gps_accuracy_meters` (default 30) diterapkan pada
  `create_request`, `create_geo_tag`, check-in dan check-out; akurasi kosong/nol/melebihi batas ditolak.
- **Mock location** (`validate_mock_location`): `Block` menolak, `Warn` menyimpan flag dan menjadikan review.
- **Waktu server di samping waktu perangkat** (`time_flags`): `server_time`/`checkin_time`/`checkout_time` diisi
  `now_datetime()`; `device_time` disimpan setelah parsing zona waktu klien; selisih disimpan dalam detik dan
  diberi flag `time_skew_flagged` (|selisih| > `device_time_skew_minutes`) serta `late_sync`
  (selisih positif > `late_sync_minutes`). Perangkat tanpa waktu perangkat tetap disimpan dengan flag
  `device_time_missing` di `review_reasons`.
- `review_required`/`review_reasons` dihitung server. Kode alasan: `mock_location`, `device_time_missing`,
  `time_skew`, `late_sync` (request/geo-tag); `mock_location`, `outside_radius`, `no_coordinates`,
  `checkout_outside_radius`, `gps_off`, `checkin_time_skew`, `checkin_late_sync`,
  `checkin_device_time_missing`, `checkout_time_skew`, `checkout_late_sync`,
  `checkout_device_time_missing` (Store Visit).

Perubahan API/controller:
- `outlet.create_request`/`create_geo_tag` menerima `device_time`, `is_mock_location`, `device_id`, `app_version`;
  controller `Outlet Request`/`Geo Tag Request` memvalidasi foto/akurasi/mock/duplikat dan menolak pengaju
  mereview pengajuannya sendiri (`review_request`/`review_geo_tag` cek `requested_by == frappe.session.user`;
  controller cek juga `reviewed_by` dan memaksa reviewer = session user).
- `Visit` check-in/check-out: akurasi minimum, foto privat baru, koordinat valid, mock, serta flag waktu
  check-in/check-out; `VISIT_FIELDS`/`LIST_FIELDS` mengembalikan field review/waktu terbaru.
- `utils/geo.py`: `has_coordinates` menganggap `None` atau `(0, 0)` sebagai tanpa koordinat (kolom Float Frappe
  menyimpan `0` untuk field kosong). Dipakai `Store Visit` (geo_status `Unknown`), `Geo Tag Request`
  (`distance_from_existing_m`), dan `outlet.nearby`; outlet tanpa koordinat tidak lagi dianggap berada di 0,0.
- Review/approval mobile tetap diblokir oleh auth hook Tahap 2 (`review_request`, `review_geo_tag`,
  `supervision.*`, mutasi REST umum).
- Script Report baru **`SFA Visit Review`** (`sfa_mobile/report/sfa_visit_review/`) untuk Sales Manager/System
  Manager: daftar Store Visit dengan `review_required = 1` (luar radius, tanpa koordinat, mock, selisih waktu,
  terlambat sinkron), filter tanggal & Sales Person, ringkasan jumlah per alasan. Link ditambahkan ke Workspace
  dan Sidebar `SFA Mobile` (card Laporan SFA).

Test backend baru (`sfa_mobile/tests/test_field_audit.py`, 7 test):
- Positif: pengajuan outlet unik (tanpa flag review) tersimpan dengan `server_time`/`device_time`; foto privat
  milik user diterima; manager non-pengaju dapat menyetujui; geotag/visit check-in/out dengan data valid;
  kunjungan luar radius/tanpa koordinat/terlambat sinkron masuk review; laporan `SFA Visit Review` menampilkan
  kunjungan review untuk Sales Manager.
- Negatif: duplikat nomor HP (`62…` vs `08…`), nama mirip, radius koordinat, dan duplikat terhadap pengajuan
  `Pending` ditolak; pengaju (walau ber-role Sales Manager) ditolak saat `review_request`/`review_geo_tag`;
  foto kosong, foto publik, foto milik user lain, foto terlampir ke dokumen lain, dan
  foto yang sudah dipakai ditolak; insert langsung `Outlet Request` tanpa foto tetap ditolak controller;
  mock `Block` ditolak; akurasi di bawah minimum/ kosong ditolak untuk outlet, geotag, check-in, check-out;
  foto check-out publik/milik user lain/sama dengan foto check-in ditolak; `mock_location_action=Warn` dan
  selisih waktu/sinkron terlambat hanya menandai `review_required`/`review_reasons`; laporan menolak Sales User.

Test lama disesuaikan agar memakai foto privat nyata (`SFATestCase.make_photo`: JPEG valid milik user),
`accuracy` dalam batas, dan `device_time`; `TestOutletApi` membersihkan pengajuan/customer uji antar method
karena pengujian berbagi transaksi kelas. `test_visit_api.py`, `test_stock_order_sync.py` juga diperbarui.

`bench migrate`:
1. Backup site (`bench --site <site> backup --with-files`).
2. Deploy kode lalu `bench --site <site> migrate`: menambah field/kolom baru pada `SFA Settings`,
   `Outlet Request`, `Geo Tag Request`, `Store Visit`, membuat Script Report `SFA Visit Review`, dan
   memperbarui Workspace/Sidebar. `after_migrate` idempotent (mengisi default setting baru bila kosong).
3. `bench --site <site> clear-cache` lalu restart web/worker/RQ. Deploy Flutter bersama server karena
   aplikasi versi lama tidak mengirim `device_time`/`is_mock_location` untuk NOO/geo-tag (tetap diterima
   tetapi ditandai review `device_time_missing`/memakai nilai default).
4. Data lama tidak diubah retroaktif (field baru kosong/`review_required=0`); admin dapat menyaring data
   lama lewat laporan/field baru setelah ada aktivitas baru. Foto lama tidak divalidasi ulang; hanya
   transaksi baru yang melewati `validate_photo`.

Rollback:
- `git revert <commit-tahap-fraud-3>` lalu deploy ulang dan `bench --site <site> migrate`; hapus Script
  Report `SFA Visit Review` bila masih ada (atau revert file report + migrate). Kolom tambahan boleh
  dibiarkan (tidak dipakai kode lama) atau drop via `bench --site <site> mariadb` setelah backup; setting
  baru tidak berbahaya. Restart proses web/worker.
- File foto privat yang sudah diunggah tetap ada di `private/files` (tidak dihapus rollback); antrean
  offline di HP tetap tersimpan. Rollback Flutter tidak disarankan tanpa sinkron antrean lebih dulu karena
  validasi server Tahap 3 menolak data tanpa foto/akurasi/time yang sesuai.

## Pengerasan anti-fraud — Tahap 4 (selesai): order, piutang, retur, stok

Tidak ada perubahan pada core `frappe`/`erpnext`/`hrms` dan tidak ada DocType baru. Semua kontrol
memakai fitur native (Sales Order/Sales Invoice/Payment Entry/Stock Reconciliation, Workflow dan
Workflow Transition Condition, Series, Customer Credit Limit, Sales Team, Route Plan, Bank
Reconciliation Tool) ditambah field kecil pada DocType existing dan dua Script Report.

### 1. Kredit, invoice overdue, dan pisah nota
- `utils/catalog.py::get_credit_status` kini menghitung `overdue`, `overdue_count`, `overdue_amount`,
  dan `overdue_invoices` dari Sales Invoice submitted `outstanding_amount > 0` dengan `due_date < hari
  ini` (`is_return=0`). Outstanding tetap memakai `get_customer_outstanding` native ERPNext yang sudah
  memasukkan Sales Order submitted terbuka.
- `utils/order_guard.py` (baru) mengevaluasi risiko setiap Sales Order pada `validate`:
  - batas kredit (termasuk open SO + draft customer yang sama dalam jendela pendek),
  - invoice overdue,
  - **pisah nota**: beberapa Sales Order customer/company yang sama dalam
    `split_invoice_window_hours` (default 24); nilai gabungan dibandingkan dengan
    `split_invoice_threshold_amount` (0 = memakai Credit Limit customer) dan dihitung sebagai
    `custom_sfa_split_invoice_total`/`custom_sfa_split_invoice_count`.
  - `credit_limit_action=Block` menolak order melebihi limit; `overdue_invoice_action=Block` menolak
    order bila ada invoice overdue. Mode `Warn` menyimpan order tetapi menandai
    `custom_sfa_credit_flag`/`custom_sfa_split_invoice_flag`/`custom_sfa_requires_escalation` dan
    `custom_sfa_escalation_reason`.
  - Risiko dihitung ulang saat `workflow_action` (`Ajukan`, `Setujui`) dan `before_submit`, sehingga
    invoice overdue/limit baru tetap memblokir persetujuan.
- Workflow `SFA Sales Order Approval` ditambah state `Menunggu Persetujuan Eskalasi`. Transisi
  `Draf → Ajukan` memakai **Workflow Transition Condition**:
  - normal (`not doc.custom_sfa_requires_escalation`) → `Menunggu Persetujuan`,
  - eskalasi (`doc.custom_sfa_requires_escalation`) → `Menunggu Persetujuan Eskalasi`.
  Kedua state disetujui Sales Manager di Desk; mobile tetap tidak dapat `Setujui`/`Tolak` (auth hook
  Tahap 2 + filter `_workflow_actions`).
- Agar persetujuan eskalasi dapat di-submit tanpa mengubah core, `setup.py::ensure_credit_controller`
  mengatur `Accounts Settings.credit_controller = "Sales Manager"` (mekanisme override native
  ERPNext). Pengguna tanpa role itu tetap ditolak `check_credit_limit`; `order_guard` tetap menolak
  lebih dulu bila `credit_limit_action=Block`.
- Field baru Sales Order (read-only, diisi server; diperlukan karena tidak ada field native untuk
  flag/ alasan eskalasi dan nilai gabungan pisah nota): `custom_sfa_credit_flag`,
  `custom_sfa_split_invoice_flag`, `custom_sfa_split_invoice_total`,
  `custom_sfa_split_invoice_count`, `custom_sfa_requires_escalation`,
  `custom_sfa_escalation_reason`.
- Warning API baru: `overdue_invoice` dan `split_invoice_detected` (selain `credit_limit_exceeded` dan
  `insufficient_stock`); `order.credit_status` mengembalikan `overdue_invoice_action` dan daftar
  invoice overdue.

### 2. Retur memakai Workflow
- Workflow baru `SFA Sales Invoice Return Approval` (state field `workflow_state` otomatis dibuat
  Workflow): `Draf → Menunggu Supervisor → Disetujui Supervisor → Diterima Gudang` (docstatus 1),
  dengan `Ditolak` dan `Perbaiki Retur`. State `Selesai` (docstatus 1) adalah state pertama untuk
  invoice penjualan biasa yang di-submit langsung, sehingga alur canvass normal tidak berubah.
- `canvass.create_return` kini membuat Sales Invoice retur **draft** lalu menjalankan transisi
  `Ajukan Retur` → `Menunggu Supervisor`; belum mengurangi stok/mengurangi piutang. Sales Manager
  menyetujui di Desk (`Setujui Retur`), lalu Stock User/Stock Manager menjalankan `Terima Barang`
  yang men-submit nota kredit dan mengembalikan barang ke gudang kendaraan.
- `sales_invoice_before_submit` menolak submit Sales Invoice retur (canvass maupun retur SFA lain) kecuali `workflow_state = Diterima
  Gudang` dan user ber-role gudang; role gudang dibatasi hanya memproses retur (tidak boleh membuat/
  mengubah Sales Invoice biasa). `validate_canvass_sales_invoice` mengizinkan role workflow memproses
  retur pada sesi `Open`/`Closed`, dan tetap menolak sesi `Reconciled`/`Cancelled`.
- `_returned_qty_map` menghitung retur draft + submitted kecuali state `Ditolak`, sehingga retur
  pending mengunci qty yang sudah diajukan. `session_detail` menambahkan `pending_returns`;
  `session_reconcile` tetap menolak draft Sales Invoice (termasuk retur pending).
- Custom DocPerm ditambah untuk role workflow: `Stock User`/`Stock Manager` read/write/submit Sales
  Invoice dan read Account; `Sales Manager` write Sales Invoice + read Account (approval ERPNext
  memerlukan validasi akun), dengan guard di `events.py` agar Sales Manager hanya memproses retur
  canvass.

### 3. Penagihan: nomor bukti server dan setoran harian
- Field baru Payment Entry `custom_sfa_receipt_no` (Data unique, read-only, no_copy) diisi server
  oleh `utils/billing_guard.py::ensure_receipt_number` pada insert: `SFA-RCPT-YYYYMMDD-######` untuk
  Receive dan `SFA-RFND-YYYYMMDD-######` untuk Pay, memakai series native `tabSeries` (`getseries`).
  Nilai dari klien diabaikan/ditimpa; perubahan pada dokumen existing dikembalikan ke nilai server.
- `billing.PAYMENT_FIELDS` dan `canvass.PAYMENT_BRIEF_FIELDS` mengembalikan `custom_sfa_receipt_no`
  pada `payment_draft`, `payment_draft_list`, `payment_draft_detail`, `canvass.payment`, dan sync push.
- Script Report baru **`SFA Daily Deposit`** (Accounts User/Sales Manager/System Manager): rekap sesi
  canvass `Closed`/`Reconciled` per tanggal, kas seharusnya, setoran, selisih, dan rincian setoran
  (mode, nominal, referensi). Accounts mencocokkan setoran harian dengan mutasi bank melalui
  **Bank Reconciliation Tool** native ERPNext pada akun bank/ Payment Entry terkait; laporan menjadi
  daftar kontrol harian sebelum rekonsiliasi.

### 4. Stok: Stock Reconciliation blind count + approval
- Workflow baru `SFA Stock Reconciliation Approval`: `Draft Hitung → Menunggu Persetujuan →
  Disetujui` (docstatus 1) / `Ditolak` / `Perbaiki Hitung`. `before_submit` menolak submit selain
  state `Disetujui` oleh Stock Manager/System Manager (Administrator tetap untuk fixture), dan
  mengisi `custom_sfa_approved_by`/`custom_sfa_approved_at`.
- Field baru Stock Reconciliation (diperlukan untuk blind count/idempotensi/approval yang tidak ada
  di native): `custom_sfa_blind_count` (default 1), `custom_sfa_blind_count_uuid` (unique),
  `custom_sfa_approved_by`, `custom_sfa_approved_at`.
- API khusus Desk (`sfa_mobile.api.v1.stock_count`, ditolak untuk token mobile):
  - `blind_count_template(company, warehouse, search/item_group)` mengembalikan daftar item aktif
    **tanpa qty sistem** (`system_qty_hidden=true`).
  - `create_blind_count(uuid, company, warehouse, items, posting_date, remarks)` membuat Stock
    Reconciliation draft (idempotent UUID; payload berbeda → `conflict`), hanya field hitung yang
    dikembalikan (tanpa `current_qty`/valuation).
  - `submit_blind_count(name)` menjalankan `Ajukan Hitung`; `review_blind_count(name, action)` hanya
    Stock Manager/System Manager (`Setujui Hitung`/`Tolak Hitung`). Approval men-submit dokumen dan
    menyesuaikan Bin ke qty hasil hitung.
- Custom DocPerm Stock Reconciliation: Stock User create/write/read (tanpa submit), Stock Manager
  create/write/read/submit.
- Pengingat berkala: `SFA Settings.stock_count_interval_days` (default 30; 0 = mati) dan task harian
  `sfa_mobile.tasks.ensure_periodic_stock_count_reminders` membuat ToDo untuk gudang berstok yang
  belum memiliki Stock Reconciliation submitted dalam interval (tanpa duplikat ToDo terbuka).

### 5. Offboarding sales (Desk)
- `utils/offboarding.py` + `api/v1/offboarding.py` (`preview`, `execute`) hanya untuk role System
  Manager di Desk; path ditolak untuk token mobile (`is_mobile_desk_only_path`). Langkah idempotent:
  1. Validasi user target (bukan Administrator/diri sendiri) dan user pengganti aktif yang terhubung
     Employee + Sales Person.
  2. Susun daftar konfirmasi piutang per toko (`receivables_by_customer`): Sales Invoice submitted
     outstanding > 0 milik Sales Person lama (atau customer miliknya), termasuk total overdue.
  3. Alihkan `Customer.custom_sfa_sales_person` dan baris `Sales Team` customer ke Sales Person
     pengganti; alihkan `Route Plan` (`sales_person` dan `user`) yang belum Cancelled.
  4. Cabut token mobile (`revoke_mobile_tokens`), tandai `SFA Device` aktif/pending `Revoked`,
     nonaktifkan User, dan `clear_sessions`.
  5. Tambahkan komentar audit pada User; panggilan ulang mengembalikan `already_done=true` tanpa
     memindahkan ulang.
- Script Report baru **`SFA Receivable Confirmation`** (Sales Manager/Accounts User/System Manager)
  dengan filter Sales Person + Company untuk lembar konfirmasi piutang per outlet saat serah terima.
- Kedua Script Report didaftarkan ke Workspace/Sidebar `SFA Mobile` (card Laporan SFA).
- `SFA Settings` baru: `overdue_invoice_action` (default `Warn`), `split_invoice_window_hours`
  (default 24), `split_invoice_threshold_amount` (default 0),
  `stock_count_interval_days` (default 30); semuanya diekspos aman di `auth.app_config` kecuali
  interval tidak diwajibkan di Flutter.

Test backend baru (`sfa_mobile/tests/test_stage4_antifraud.py`, 4 test):
- Positif: order pertama normal → `Menunggu Persetujuan`; order kedua dalam jendela yang sama
  menghitung open SO + draft, memicu `credit_limit_exceeded` + `split_invoice_detected`, flag
  eskalasi, dan transisi ke `Menunggu Persetujuan Eskalasi` lalu disetujui Sales Manager; invoice
  overdue memberi warning/eskalasi; re-check approval memblokir saat overdue baru muncul (mode
  Block) lalu lolos setelah mode Warn; nomor bukti pembayaran Receive unik untuk tiap draft, replay
  UUID mengembalikan nomor sama, nomor palsu dari klien ditimpa nomor server dan perubahan nomor
  diabaikan; laporan setoran harian menampilkan sesi/deposit; blind count template tidak memuat qty
  sistem, count draft tidak mengubah Bin, approval Stock Manager mengubah Bin ke hasil hitung, reject
  tidak mengubah Bin, reminder membuat ToDo; offboarding menonaktifkan user, mencabut token,
  me-revoke device, memindahkan Customer/Sales Team/Route Plan, menampilkan daftar piutang, dan
  idempotent.
- Negatif: `credit_limit_action=Block` menolak order tanpa membuat dokumen; `overdue_invoice_action=Block`
  menolak order; persetujuan manager ditolak saat risiko baru terdeteksi; submit langsung Stock
  Reconciliation blind count ditolak sebelum disetujui; Stock User tidak dapat `review_blind_count`;
  Sales Manager tidak dapat memanggil offboarding; offboarding tanpa pengganti atau target
  Administrator ditolak tanpa menonaktifkan user; endpoint `stock_count.*`/`offboarding.*` ditandai
  khusus Desk dan mutasi `/api/resource/Stock Reconciliation` diblokir untuk token mobile.
- Test lama disesuaikan: `test_canvass.py` menjalankan alur retur baru (draft → Setujui Retur →
  Terima Barang), menguji larangan submit/self-approve, dan memeriksa nomor bukti pembayaran;
  `TestOrderApi` membersihkan Sales Order antar method agar deteksi pisah nota terisolasi.

`bench migrate`:
1. Backup site (`bench --site <site> backup --with-files`).
2. Deploy kode lalu `bench --site <site> migrate` — menambah field baru, tiga Workflow (Sales Order
   diperbarui, Sales Invoice retur, Stock Reconciliation) beserta state/action/transition condition,
   dua Script Report, link Workspace/Sidebar, Custom DocPerm, default `SFA Settings` baru, dan
   `Accounts Settings.credit_controller = Sales Manager`. `after_migrate` idempotent.
3. `bench --site <site> clear-cache` lalu restart web/worker/RQ. Deploy Flutter Tahap 4 bersamaan
   karena aplikasi lama belum menampilkan status retur draft/escalation dan nomor bukti pembayaran.
4. Verifikasi: `Workflow` aktif untuk Sales Order, Sales Invoice, Stock Reconciliation; `SFA Settings`
   berisi 4 setting baru; `Accounts Settings.credit_controller` = `Sales Manager`.
5. Operasional: Sales Manager memproses retur dan eskalasi order di Desk; Stock User membuat hitung
   blind count via API/Desk dan Stock Manager menyetujui; Accounts memakai laporan `SFA Daily Deposit`
   + Bank Reconciliation Tool; System Manager menjalankan offboarding lewat Desk/console:
   `bench --site <site> execute sfa_mobile.api.v1.offboarding.preview --kwargs '{"user":"..."}'` dan
   `bench --site <site> execute sfa_mobile.api.v1.offboarding.execute --kwargs '{"user":"...","replacement_user":"...","reason":"..."}'`.

Rollback:
- `git revert <commit-tahap-fraud-4>` lalu deploy ulang dan `bench --site <site> migrate`. Nonaktifkan
  Workflow baru via Desk bila perlu sebelum revert; hapus Script Report baru bila masih ada. Kolom
  custom field baru tidak berbahaya bila ditinggalkan; hapus Custom Field terkait lewat Desk lalu
  `bench --site <site> migrate` bila ingin bersih. Kembalikan `Accounts Settings.credit_controller`
  ke nilai sebelumnya bila tidak diinginkan.
- Antrean offline di HP tetap aman; tetapi retur yang sudah dibuat sebagai draft Workflow pada server
  perlu diproses/dibatalkan sebelum rollback kode karena kode lama langsung submit retur. Nomor bukti
  pembayaran yang sudah terbit tetap unik di `tabSeries`; rollback tidak menghapus dokumen Payment
  Entry. Backup site sebelum migrate wajib untuk rollback penuh bila diperlukan.

## Pengerasan anti-fraud — Tahap 5 (selesai): pengurangan custom field

Tahap ini memindahkan data ke fitur native ERPNext/HRMS/Frappe tanpa mengubah core.
UUID idempotensi (`custom_sfa_uuid` pada Sales Order, Sales Invoice, Payment Entry,
Stock Entry, Employee Checkin, dan UUID Canvass Session/Outlet Request/Geo Tag/Route
Plan/Stock Reconciliation) tetap dipertahankan.

### Pemetaan field yang dihapus

| Field lama | Pengganti native | Catatan migrasi |
|---|---|---|
| `Employee.custom_sfa_user` | `Employee.user_id` | Patch menyalin nilai; konflik dengan `user_id` lama dicatat ke Error Log dan nilai lama SFA dipertahankan. |
| `Employee.custom_sfa_default_warehouse` | `User Permission` Warehouse dengan `is_default=1` | Patch membuat/menandai permission default untuk user Employee; default Warehouse lain milik user yang sama dilepas. |
| `Warehouse.custom_sfa_is_vehicle_warehouse` | `Warehouse.warehouse_type` = `Vehicle` | Patch membuat Warehouse Type `Vehicle` lalu mengisi `warehouse_type` untuk gudang bertanda kendaraan. |
| `Stock Entry.custom_sfa_purpose` | `Stock Entry Type` `SFA Canvass Load` / `SFA Canvass Return` | Kedua tipe memakai purpose native `Material Transfer`; API mengembalikan `canvass_purpose` turunan. |
| `Customer.custom_sfa_sales_person` | `Customer.sales_team` | Patch menambah baris Sales Team 100% untuk setiap customer lama yang punya nilai. |
| `Sales Order.custom_sfa_sales_person` | `Sales Order.sales_team` | Patch menambah baris Sales Team untuk dokumen lama. |
| `Sales Invoice.custom_sfa_sales_person` | `Sales Invoice.sales_team` | Patch menambah baris Sales Team untuk dokumen lama; fallback atribusi Customer tetap dipakai untuk invoice tanpa Sales Team. |

Field `custom_sfa_sales_person` **tetap dipertahankan** di `Payment Entry` dan
`Employee Checkin` karena kedua DocType native tersebut tidak memiliki child table
`Sales Team`; menghapusnya akan menghilangkan scope/atribusi yang tidak punya padanan
native. Field lain di luar daftar di atas tidak diubah.

### Keamanan scope Sales Person

Frappe `User Permission` pada `Sales Person` hanya memeriksa link langsung pada query
list; child table `Sales Team` tidak difilter otomatis oleh query list. Karena itu
`hooks.py` memasang:

- `permission_query_conditions` untuk `Customer`, `Sales Order`, `Sales Invoice` →
  `sfa_mobile.utils.sales_team.sales_team_permission_query` (SQL `exists` ke `tabSales Team`).
- `has_permission` untuk ketiga DocType yang sama →
  `sfa_mobile.utils.sales_team.sales_team_has_permission` (menolak dokumen tanpa baris
  `Sales Team` atau dengan Sales Person di luar izin user).

Sebelum menghapus field lama, patch `sfa_mobile.patches.migrate_stage5_native_fields`
menjalankan preflight `_assert_sales_team_permission_safe()`: memastikan DocType punya
tabel `Sales Team`, field `Sales Team.sales_person` ada, kedua hook permission aktif,
dan semua dokumen lama dengan `custom_sfa_sales_person` sudah punya baris Sales Team
yang cocok. Bila gagal, patch berhenti dan field lama tidak dihapus.

Dokumen lama yang sudah tidak punya nilai `custom_sfa_sales_person` dan tidak punya baris
`Sales Team` akan tersembunyi bagi user ber-Sales Person permission sampai admin mengisi
Sales Team-nya (sengaja strict agar tidak ada kebocoran lintas sales).

Kode API memakai helper `utils/sales_team.py` (`get_sales_person`, `attach_sales_person`,
`parents_for_sales_persons`, `customers_for_sales_person`) dan
`utils/native_fields.py` (`is_vehicle_warehouse_name`, `stock_entry_type_for_purpose`,
`canvass_purpose_for_stock_entry`). Respons API kini mengirim field native `sales_person`
(hasil turunan Sales Team), `warehouse_type`/`is_vehicle`, dan `canvass_purpose` untuk
Stock Entry canvass.

### File berubah

- `sfa_mobile/fixtures/custom_field.json` — menghapus 7 custom field lama; urutan
  `insert_after` disesuaikan.
- `sfa_mobile/hooks.py` — hook `permission_query_conditions` dan `has_permission`.
- `sfa_mobile/setup.py` — `ensure_native_records()` pada `after_install`/`apply_setup`.
- `sfa_mobile/patches.txt` + `sfa_mobile/patches/migrate_stage5_native_fields.py` — patch migrasi idempotent.
- `sfa_mobile/utils/sales_team.py` (baru), `sfa_mobile/utils/native_fields.py` (baru).
- `sfa_mobile/utils/context.py`, `catalog.py`, `canvass.py`, `supervision.py`, `offboarding.py`.
- `sfa_mobile/api/v1/order.py`, `billing.py`, `outlet.py`, `canvass.py`, `sync.py`, `visit.py`, `route.py`.
- `sfa_mobile/sfa_mobile/doctype/canvass_session/canvass_session.py`,
  `sfa_mobile/sfa_mobile/doctype/store_visit/store_visit.py`.
- Test: `sfa_mobile/tests/test_stage5_native_fields.py` (baru) dan penyesuaian test lama
  (`base.py`, `test_canvass.py`, `test_billing_supervision.py`, `test_stage4_antifraud.py`,
  `test_stock_order_sync.py`, `test_outlet_api.py`, `test_field_audit.py`,
  `test_visit_api.py`, `test_permissions.py`).

### Test baru

`sfa_mobile/tests/test_stage5_native_fields.py` (7 test):

- Positif: custom field lama sudah tidak ada di Meta; UUID tetap ada; Warehouse Type
  `Vehicle` dan dua Stock Entry Type tersedia; patch `execute()` ulang idempotent;
  `Employee.user_id` dipakai context dan default warehouse dibaca dari
  `User Permission.is_default`; tanpa default, gudang non-kendaraan dipilih; Sales Team
  dapat dibaca sebagai primary sales person; scope Sales Team mengizinkan sales pemilik
  melihat Customer/Sales Order/Sales Invoice.
- Negatif: sales lain tidak melihat dokumen lewat `frappe.get_list` (jalur REST list),
  `has_permission`/`check_permission` menolak akses langsung, customer tanpa Sales Team
  ditolak untuk user ber-Sales Person permission, query condition tidak memuat Sales
  Person lain, dan mutasi generic REST `/api/resource/Sales Order/<name>` tetap diblokir.
- Patch helper: `_ensure_sales_team_row` menambah baris Sales Team untuk dokumen lama dan
  idempotent saat diulang; `_set_default_warehouse_permission` membuat/menandai User
  Permission default.

Test backend tidak dapat dijalankan di lingkungan ini karena bench/Frappe/ERPNext tidak
terpasang; `python3 -m compileall sfa_mobile` bersih.

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate`. Patch
   `sfa_mobile.patches.migrate_stage5_native_fields` berjalan di `post_model_sync`:
   membuat Warehouse Type dan Stock Entry Type, memigrasikan data, memverifikasi hook
   permission dan kelengkapan Sales Team, lalu menghapus 7 Custom Field lama.
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi di Desk/console:
   - `Custom Field` untuk 7 nama lama tidak ada; `Sales Order`/`Sales Invoice` masih
     punya `custom_sfa_uuid`.
   - `Warehouse Type` `Vehicle` dan `Stock Entry Type` `SFA Canvass Load`/`SFA Canvass Return` ada.
   - `User Permission` Warehouse default untuk employee lama terisi.
   - Sales Team Customer/Sales Order/Sales Invoice lama terisi.
   - Sebagai sales user, `frappe.get_list` hanya mengembalikan dokumen dengan Sales Team miliknya.
5. Deploy Flutter Tahap 5 bersamaan; aplikasi versi baru membaca `sales_person`,
   `warehouse_type`/`is_vehicle`, dan `canvass_purpose` (model lama masih menerima
   fallback key legacy bila ada).

### Rollback

- **Rollback penuh data**: restore backup site yang diambil sebelum migrate
  (`bench --site <site> restore ... --with-files`), lalu deploy kode versi sebelumnya.
  Ini mengembalikan 7 field khusus beserta kolom datanya.
- **Rollback kode tanpa restore backup**: `git revert <commit-tahap-fraud-5>`, deploy ulang,
  lalu `bench --site <site> migrate`. Fixture lama akan membuat kembali Custom Field kosong;
  kode lama membutuhkan nilai field lama, jadi lakukan backfill dari data native
  (`Employee.user_id`, `User Permission` default Warehouse, `Warehouse.warehouse_type`,
  Stock Entry Type canvass, Sales Team Customer/Sales Order/Sales Invoice) sebelum trafik
  lapangan diarahkan ke versi lama. Warehouse Type dan Stock Entry Type native tidak
  berbahaya bila ditinggalkan.
- Data Payment Entry/Employee Checkin `custom_sfa_sales_person` tidak berubah pada rollback.
  Antrean offline HP tetap aman karena UUID tidak dihapus.

## Pengerasan anti-fraud — Tahap 6 (Monitoring, Notification, HRMS)

Tahap 6 menutup kebutuhan monitoring supervisor dan integrasi HRMS tanpa menambah
DocType inti baru:

- **7 metrik monitoring** di `utils/monitoring.py`:
  1. retur per sales,
  2. kunjungan luar radius,
  3. order akhir bulan vs retur awal bulan,
  4. outlet baru tanpa repeat order,
  5. aging piutang per sales,
  6. selisih setoran,
  7. pisah nota.
  Metrik tersedia lewat `api/v1/monitoring.py` (`definitions`, `summary`, `metric`)
  yang **Desk-only**; semua endpoint prefix `sfa_mobile.api.v1.monitoring.` masuk
  `MOBILE_DESK_ONLY_PATHS` sehingga token mobile ditolak. Scope `Sales Manager`
  tetap dibatasi User Permission subtree `Sales Person`; role keuangan/gudang
  (`Accounts User`, `Accounts Manager`, `Stock Manager`, `System Manager`) melihat
  seluruh sales.
- **Notification native Frappe** (`monitoring_setup.ensure_monitoring_notifications`):
  Sales Order eskalasi, retur menunggu supervisor, kunjungan perlu review, outlet
  request baru, selisih setoran canvass, dan Stock Reconciliation menunggu
  persetujuan. Semua memakai channel `System Notification` (tanpa ketergantungan
  konfigurasi email) dengan recipient role.
- **Assignment Rule native Frappe** (`monitoring_setup.ensure_monitoring_assignment_rules`):
  Round Robin untuk Sales Order eskalasi, retur supervisor, Outlet Request,
  Stock Reconciliation, dan selisih setoran; semua hari aktif, user diambil dari
  role aktif (fallback Administrator bila belum ada user role agar rule tidak
  gagal validasi).
- **Insights** (`monitoring_setup.ensure_insights_monitoring`): bila app Insights terpasang,
  setup membuat workbook `SFA Monitoring Anti-Fraud` berisi 7 native SQL query
  (`is_native_query=1`, `data_source="Site DB"`), 7 Table chart, dan dashboard
  `SFA Monitoring Anti-Fraud` (jendela 30 hari via `curdate()`). Bila Insights
  tidak terpasang, setup melewati bagian ini tanpa menggagalkan migrate.
- **HRMS**:
  - `utils/hrms.py::ensure_field_shift` membuat Shift Type `SFA Field`
    (`Strictly based on Log Type in Employee Checkin`, auto attendance nonaktif).
  - `ensure_shift_assignment` membuat `Shift Assignment` aktif **submitted** agar
    `Employee Checkin.fetch_shift()` HRMS mengisi `shift` dan `offshift=0`;
    dipanggil lazily oleh API `attendance.checkin`/`checkout`.
  - `ensure_expense_claim_types` membuat Expense Claim Type `Biaya Lapangan`
    dengan akun Expense default per company.
  - `api/v1/expense.py`: `options`, `create_claim`, `list_claims`, `detail` untuk
    Sales User/Canvasser dengan validasi server (jenis biaya, nominal > 0, tanggal
    tidak di masa depan, maksimal 20 baris), UUID idempotent, approver Sales
    Manager, dan draft approval `Draft` (approval/posting tetap di Desk HRMS).
    Operasi offline `expense_claim` didispatch oleh `api/v1/sync.py`.
  - Custom field `Expense Claim-custom_sfa_uuid` ditambahkan di fixture untuk
    idempotensi; Sales Manager mendapat Custom DocPerm read/write/submit Expense
    Claim.

### File berubah (Tahap 6)

- Baru: `sfa_mobile/utils/monitoring.py`, `sfa_mobile/utils/monitoring_setup.py`,
  `sfa_mobile/utils/hrms.py`, `sfa_mobile/api/v1/monitoring.py`,
  `sfa_mobile/api/v1/expense.py`, `sfa_mobile/tests/test_stage6_monitoring.py`.
- Diubah: `sfa_mobile/setup.py` (hook setup Tahap 6 + permission Expense Claim
  Sales Manager), `sfa_mobile/utils/security.py` (monitoring Desk-only),
  `sfa_mobile/api/v1/attendance.py` (Shift Assignment + respons `shift`/`offshift`),
  `sfa_mobile/api/v1/sync.py` (dispatch `expense_claim`),
  `sfa_mobile/fixtures/custom_field.json` (`Expense Claim-custom_sfa_uuid`),
  `sfa_mobile/tests/test_field_readiness.py` (token mobile ditolak di endpoint
  monitoring).

### Test positif dan negatif

`sfa_mobile/tests/test_stage6_monitoring.py` mencakup:

- **Positif**: tujuh metrik menghitung data uji (retur, kunjungan luar radius,
  order akhir bulan vs retur awal bulan, outlet baru tanpa repeat, aging piutang,
  selisih setoran, pisah nota); scope supervisor hanya melihat Sales Person
  subtree-nya; Notification dan Assignment Rule idempotent serta kondisi Sales
  Order terpicu (`preview_meets_condition` dan `apply_assign` membuat ToDo);
  Shift Type `SFA Field` dan satu Shift Assignment aktif membuat Employee
  Checkin memakai shift (`offshift=0`); Expense Claim offline idempotent,
  tersimpan lewat `sync.push`, dan dapat di-approve Sales Manager di Desk;
  workbook Insights berisi 7 query native + 7 chart + dashboard dan idempotent.
- **Negatif**: Sales Manager ditolak melihat Sales Person di luar subtree;
  Sales User ditolak memanggil endpoint monitoring; token mobile ditolak untuk
  path monitoring (ditambahkan ke test `test_field_readiness.py`); Expense Claim
  dengan UUID milik employee lain ditolak, nominal negatif dan tanggal masa depan
  ditolak; Sales User ditolak menyimpan approval Expense Claim (harus Desk);
  mutasi REST generik `/api/resource/Expense Claim/<name>` diblokir oleh guard
  mobile generik; bila Insights tidak terpasang, setup mengembalikan `None`.

Test backend belum dapat dijalankan di lingkungan ini karena `bench`, `frappe`,
`erpnext`, dan `hrms` tidak terpasang; `python3 -m compileall -q sfa_mobile`
bersih.

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate`. Fixture menambahkan
   `Expense Claim-custom_sfa_uuid`; `after_migrate` menjalankan
   `_apply_stage6_setup()`:
   - membuat/memperbarui 6 Notification dan 5 Assignment Rule;
   - membuat Shift Type `SFA Field` dan Expense Claim Type `Biaya Lapangan`;
   - membuat workbook/query/chart/dashboard Insights bila Insights terpasang;
   - menambah Custom DocPerm Expense Claim untuk Sales Manager.
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi di Desk:
   - Role `Sales Manager` membuka endpoint/SQL monitoring; token mobile ditolak.
   - Notification & Assignment Rule `SFA ...` ada dan aktif; kolom `Assignment Days`
     berisi 7 hari.
   - Shift Type `SFA Field` ada; Employee Checkin baru memiliki `shift` terisi.
   - Expense Claim Type `Biaya Lapangan` memiliki akun Expense per company;
     pengajuan muncul sebagai Draft dengan `expense_approver`.
   - Jika Insights terpasang, workbook `SFA Monitoring Anti-Fraud` berisi 7 query
     native dan dashboard 1 halaman.

### Rollback

- **Data**: restore backup site sebelum migrate bila perlu mengembalikan data
  Notification/Assignment Rule/Expense Claim Type/workbook Insights.
- **Kode**: `git revert <commit-tahap-6>` lalu `bench --site <site> migrate`.
  Setup idempotent dapat dijalankan ulang; dokumen native yang sudah dibuat
  (Notification, Assignment Rule, Shift Type, Expense Claim Type, workbook
  Insights) aman dibiarkan atau dihapus manual dari Desk. Jangan hapus
  `Expense Claim` yang sudah diajukan; field `custom_sfa_uuid` dapat dipertahankan
  untuk mencegah duplikasi saat rollback/migrate ulang.
- Antrean offline `expense_claim` di HP tidak dihapus oleh rollback server; setelah
  server kembali ke kode yang mendukung Tahap 6, antrean akan diproses dengan UUID
  yang sama tanpa duplikat.

## Tahap 1 (baru) — antrean transaksi aman dan jejak audit

Tahap ini menutup celah antrean offline di HP tanpa mengubah core Frappe/ERPNext/HRMS.

### DocType baru: `Queue Action Log`

Alasan: tidak ada DocType standar ERPNext/Frappe untuk mencatat keputusan operator mobile
terhadap antrean offline (pembuangan draft order atau pilihan "Gunakan Data Server").
`Sync Log` adalah log per batch sinkronisasi, bukan log per keputusan antrean.

Field utama: `action_uuid` (unik, idempotensi), `action_type` (`Discard`/`Use Server`),
`transaction_type` (jenis operasi antrean), `transaction_uuid`, `server_reference`,
`user` (aktor dari sesi), `acted_at` (waktu aksi perangkat), `received_at`,
`device_id`, `app_version`, `reason`, `local_payload` (JSON nilai/data lokal),
`server_value` (JSON data server untuk konflik).

Aturan server:
- Hanya `sales_order` / `sales_order_update` (draft order) yang boleh dicatat sebagai `Discard`;
  operasi pembayaran, nota canvass, retur, absensi, dan kunjungan ditolak dengan error validasi.
- `Discard` wajib memiliki `reason`.
- `Use Server` untuk transaksi uang (`payment_entry_draft`, `canvass_invoice`,
  `canvass_return`, `canvass_payment`, `expense_claim`) wajib memiliki `local_payload`
  (salinan data lokal tetap tersimpan di server).
- `user` selalu diambil dari `frappe.session.user`; mencoba mengaku pengguna lain ditolak.
  Pengguna lain yang mengirim ulang `action_uuid` milik orang lain ditolak.
- Validasi juga berlaku pada insert langsung/REST/Desk melalui controller `Queue Action Log`.

API: `sync.push` menerima tipe operasi `queue_action` (alias `queue.action`,
`queue_action_log`) dan menyimpan `Queue Action Log` secara idempoten (`success` lalu `exists`).

Menu: link `Queue Action Log` ditambahkan ke workspace dan sidebar `SFA Mobile`.

### File berubah

- Baru: `sfa_mobile/sfa_mobile/doctype/queue_action_log/` (JSON + controller + `__init__`),
  `sfa_mobile/utils/queue_actions.py`, `sfa_mobile/tests/test_queue_actions.py`.
- Diubah: `sfa_mobile/api/v1/sync.py` (dispatch `queue_action`),
  `sfa_mobile/sfa_mobile/workspace/sfa_mobile/sfa_mobile.json`,
  `sfa_mobile/sfa_mobile/sidebar/sfa_mobile/sfa_mobile.json`.

### Test positif dan negatif

`sfa_mobile/tests/test_queue_actions.py` (5 test):
- Positif: `Discard` draft order tercatat lengkap (aksi, jenis, UUID, user sesi, acted_at,
  received_at, alasan, device, app version, local_payload) dan replay menghasilkan `exists`
  dengan tetap 1 dokumen; `Use Server` transaksi uang dengan salinan lokal tercatat; payload
  berisi `user` lain tetap tersimpan sebagai user sesi; `canvass_invoice` Use Server tercatat.
- Negatif: `Discard` untuk delapan tipe transaksi lindung ditolak tanpa membuat log; `Discard`
  tanpa alasan ditolak; `Use Server` transaksi uang tanpa `local_payload` ditolak; operasi
  tanpa `owner_user`/`owner_server` atau milik pengguna lain ditolak; insert langsung `Discard`
  transaksi non-draft dan `Use Server` transaksi uang tanpa salinan lokal ditolak di controller.

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (membuat tabel, permission, dan link workspace/sidebar
   `Queue Action Log`; memerlukan `after_migrate` yang sudah ada).
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi: `Queue Action Log` tampil di workspace/sidebar; role Sales User/Canvasser dapat
   membuat log miliknya sendiri lewat `sync.push` dan Sales Manager dapat membaca; validasi
   server menolak `Discard` transaksi lindung dan `Use Server` uang tanpa salinan lokal.

### Rollback

- Kode: revert perubahan Tahap 1 lalu `bench --site <site> migrate`. DocType `Queue Action Log`
  dapat dibiarkan (data audit) atau dihapus setelah backup.
- Data: restore backup site sebelum migrate bila ingin menghilangkan dokumen log yang sudah dibuat.
- Antrean `queue_action` yang belum terkirim di HP tetap berada di perangkat; setelah server lama
  kembali, `sync.push` akan menolak tipe `queue_action` (status gagal) sampai kode Tahap 1
  dipasang kembali atau antrean ditinjau manual. Jangan hapus dokumen antrean transaksi lindung.

## Tahap 2 (baru) — PPN dihitung server dengan mekanisme standar ERPNext

Tahap ini tidak menambah DocType, custom field, atau patch data. Pajak sepenuhnya memakai
mekanisme standar ERPNext: `Tax Category`, `Tax Rule`, `Sales Taxes and Charges Template`,
`Item Tax Template`, dan template default (`is_default=1` perusahaan).

Aturan server:
- `order.create_draft`, `order.update_draft`, `canvass.invoice`, `canvass.create_return`, dan
  seluruh jalur `sync.push` menghitung pajak di server. Argumen `tax_category`,
  `taxes_and_charges`, `taxes`, dan nilai pajak lain yang dikirim HP diterima lalu diabaikan.
- `sfa_mobile/utils/taxes.py` menentukan `tax_category` lewat alamat Customer standar
  (`Accounts Settings.determine_address_tax_category_from`), mencari template lewat
  `erpnext.accounts.party.set_taxes` (Tax Rule), lalu fallback ke template default perusahaan.
  Baris pajak diambil dari template standar; item memakai `Item Tax Template` aktif; baris pajak
  tambahan dari item tax template ditambahkan dengan `set_by_item_tax_template=1`.
- Perhitungan DPP/PPN/total memakai mesin pajak ERPNext (`calculate_taxes_and_totals`), termasuk
  harga include pajak (`included_in_print_rate=1`) dan exclude pajak. Outlet tanpa PPN
  menghasilkan pajak 0 bila tidak ada Tax Rule/default template/Item Tax Template yang berlaku.
- Create/update draft Sales Order menghitung ulang total setelah pajak sebelum pemeriksaan
  limit kredit dan pisah nota. `order_guard` memakai `grand_total`/`base_grand_total` setelah
  pajak, sehingga limit kredit dan ambang pisah nota memakai total setelah PPN.
- Invoice canvass baru dihitung pajaknya sebelum insert/submit. Retur canvass menyalin
  `tax_category`, `taxes_and_charges`, baris pajak, `item_tax_template`, dan `item_tax_rate`
  dari faktur asal sehingga mengikuti faktur asal meskipun master pajak berubah.
- Respons `order` sudah memuat `net_total`, `total_taxes_and_charges`, `grand_total`; respons
  `invoice` canvass ditambah `net_total`, `base_net_total`, `total_taxes_and_charges`,
  `base_total_taxes_and_charges`.
- Dokumen submitted tidak diubah. Tidak ada patch yang mengubah draft lama; draft lama yang
  belum berisi pajak cukup dilaporkan dan akan dihitung ulang saat di-update lewat API.

### File berubah

- Baru: `sfa_mobile/utils/taxes.py`, `sfa_mobile/tests/test_taxes.py`.
- Diubah: `sfa_mobile/api/v1/order.py`, `sfa_mobile/api/v1/canvass.py`,
  `sfa_mobile/utils/canvass.py`, `sfa_mobile/utils/catalog.py`.

### Test positif dan negatif

`sfa_mobile/tests/test_taxes.py` (7 test, dijalankan di `dev-bench` site `site1.localhost`):
- Positif harga exclude PPN 11%: Sales Order qty 2 × 10.000 → DPP 20.000, PPN 2.200, total
  22.200; Invoice canvass qty 2 × 10.000 → DPP 20.000, PPN 2.200, total 22.200.
- Positif harga include PPN 11%: item 11.100 → DPP 10.000, PPN 1.100, total 11.100 untuk
  Sales Order dan invoice canvass; baris pajak `included_in_print_rate=1`.
- Positif outlet tanpa PPN: Sales Order dan invoice canvass 10.000 → PPN 0, total 10.000.
- Positif update draft Sales Order qty 1 → qty 2 menghitung ulang PPN menjadi 2.200.
- Positif fallback template default (`is_default=1`) dan `Item Tax Template` 11% sama-sama
  menghasilkan PPN 1.100 atas DPP 10.000.
- Positif retur canvass qty 3 (DPP 30.000, PPN 3.300, total 33.300) diretur qty 1 setelah
  `tax_category` customer dihapus: retur tetap mengikuti faktur asal dengan DPP -10.000,
  PPN -1.100, total -11.100; faktur asal submitted tidak berubah.
- Positif limit kredit dan pisah nota memakai total setelah pajak: subtotal 20.000 dengan PPN
  2.200 ditolak limit kredit 21.000; dua order masing-masing 22.200 ditandai pisah nota
  (`combined_total` 44.400) pada ambang 41.000 padahal subtotal sebelum pajak 40.000.
- Negatif: nilai `tax_category`, `taxes_and_charges`, `taxes`, dan total dari HP diabaikan pada
  API langsung maupun `sync.push` (pajak tetap 11% server, bukan 50% kiriman HP).
- Negatif: limit kredit memblokir order sebelum dokumen dibuat (0 Sales Order tersimpan).

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (tidak ada skema/DocType/custom field baru;
   langkah ini tetap dijalankan untuk memastikan hook dan cache konsisten).
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi konfigurasi standar ERPNext: Tax Category, Tax Rule, Sales Taxes and Charges
   Template (include/exclude), Item Tax Template bila dipakai, dan template default perusahaan.

### Rollback

- Kode: revert perubahan Tahap 2 lalu `bench --site <site> migrate`/restart. Tidak ada skema
  atau data baru yang perlu dihapus karena tahap ini tidak menambah DocType/custom field.
- Data: restore backup site sebelum deploy hanya bila perlu mengembalikan nilai dokumen draft
  yang sudah sempat di-update; dokumen submitted tidak diubah oleh kode Tahap 2.
- Antrean offline di HP tidak terpengaruh; setelah rollback server lama kembali menghitung pajak
  sesuai kode sebelumnya, dan antrean tidak perlu dihapus.

## Tahap 3 (baru) — kontrol tagihan dan laporan setoran TO

Tahap ini menambah satu custom field standar ERPNext dan satu Script Report:

- Custom field `Account-custom_sfa_sales_person` (Link ke `Sales Person`) diperlukan karena ERPNext
  tidak menyediakan relasi standar antara akun `Kas di Tangan` dan Sales Person. Field ini
  ditempatkan di dokumen `Account` agar akun kas per sales dapat diidentifikasi laporan tanpa
  DocType baru.
- Script Report `SFA Sales TO Daily Deposit` memakai `Payment Entry` standar (bukan dokumen
  transaksi baru): penerimaan tunai sales tercatat sebagai Payment Entry `Receive` ke akun kas
  sales, lalu penyetoran dicatat Akuntansi sebagai Payment Entry `Internal Transfer` dari akun kas
  sales ke bank/kas perusahaan.

Aturan server:
- Sisa yang boleh dibayar per Sales Invoice = `outstanding_amount` dikurangi total alokasi
  `Payment Entry` draft berstatus `docstatus=0`, `Receive`, party Customer untuk faktur yang sama.
- `sfa_mobile/utils/payment_limits.py` mengunci baris Sales Invoice dengan `SELECT ... FOR UPDATE`
  berurutan berdasarkan nama, lalu membaca ulang outstanding dan alokasi draft dengan locking read
  (`FOR UPDATE`). Pemeriksaan `validate_reference_limits` dijalankan di API `payment_draft`
  (setelah kunci didapat), di `submit_payment`, dan di hook `Payment Entry.validate`
  (`events.payment_entry_validate`) sehingga REST dan Desk ikut ditolak. Insert internal API yang
  sudah memegang kunci memakai flag `ignore_sfa_payment_limit`.
- Pelanggaran menghasilkan `PaymentExceedsAvailableError` dengan
  `error_code = "payment_exceeds_available"` dan pesan berisi outstanding, menunggu konfirmasi,
  dan sisa yang dapat dibayar. `sync.push` meneruskan `error_code` pada hasil operasi gagal.
- Retry dengan UUID yang sama tetap mengembalikan status `exists` (atau `conflict` bila payload
  berbeda) sebelum dan sesudah penguncian; tidak membuat Payment Entry kedua.
- `billing.outstanding` dan `canvass.session_data` menambahkan
  `pending_confirmation_amount` dan `available_amount` per faktur.
- Semua mode pembayaran tunai (`Mode of Payment.type = Cash`) untuk transaksi non-canvass
  diarahkan ke akun `Kas TO - <Sales Person>` yang dibuat otomatis di bawah group Kas perusahaan
  dan ditandai `custom_sfa_sales_person`. Bila akun bernama sama sudah ada tetapi tidak tertaut ke
  sales, atau ada lebih dari satu akun untuk sales yang sama, server menolak dengan jelas.
- Laporan `SFA Sales TO Daily Deposit` (filter company, from_date, to_date, sales_person)
  menampilkan per tanggal dan sales: saldo awal, tunai diterima, sudah disetor, belum disetor,
  tanggal terima tertua, umur tertua (hari), dan daftar Payment Entry. Pemenggalan setoran
  memakai FIFO dari penerimaan tertua; outstanding canvass dikecualikan karena setoran canvass
  memakai alur rekonsiliasi sesi canvass. Hanya role Accounts User, Sales Manager, dan System
  Manager yang boleh menjalankan laporan. Membership workspace/sidebar `SFA Mobile` ikut
  didaftarkan.

### File berubah

- Baru: `sfa_mobile/utils/payment_limits.py`, `sfa_mobile/utils/sales_cash.py`,
  `sfa_mobile/sfa_mobile/report/sfa_sales_to_daily_deposit/` (`__init__.py`, JSON report, JS
  filter, Python report), `sfa_mobile/tests/test_payment_limits.py`.
- Diubah: `sfa_mobile/api/v1/billing.py`, `sfa_mobile/api/v1/sync.py`, `sfa_mobile/events.py`,
  `sfa_mobile/utils/canvass.py`, `sfa_mobile/fixtures/custom_field.json`,
  `sfa_mobile/sfa_mobile/workspace/sfa_mobile/sfa_mobile.json`,
  `sfa_mobile/sfa_mobile/sidebar/sfa_mobile/sfa_mobile.json`,
  `sfa_mobile/tests/test_stage4_antifraud.py` (test nomor bukti palsu membuat faktur baru agar
  tidak tertahan aturan batas draft baru).

### Test positif dan negatif

`sfa_mobile/tests/test_payment_limits.py` (4 test lulus di `dev-bench` site `site1.localhost`,
23,816 detik saat dijalankan terpisah):
- Positif: faktur outstanding 100.000, draft 40.000 → `pending_confirmation_amount` 40.000 dan
  `available_amount` 60.000; retry UUID sama mengembalikan `exists` dengan Payment Entry yang
  sama; draft 60.000 berikutnya melengkapi pending 100.000 dan sisa 0.
- Negatif: draft 1.000 saat sisa 0 ditolak `payment_exceeds_available` (0 Payment Entry dibuat
  untuk UUID itu); `sync.push` mengembalikan `status=failed` dan
  `error_code=payment_exceeds_available` dengan pesan `sisa 0.0`.
- Positif/negatif submit: draft 40.000 + draft manual 70.000 (di luar API) → submit manual
  ditolak dan tetap `docstatus=0`; setelah dihapus, submit 40.000 sukses dan outstanding faktur
  100.000 menjadi 60.000. Dua draft 20.000 dan 30.000 pada faktur 50.000 dapat disubmit
  berurutan hingga outstanding 0.
- Negatif hook Desk: Payment Entry draft 60.000 sukses, draft 50.000 berikutnya ditolak hook
  `Payment Entry.validate` dan tidak ada baris referensi kedua.
- Positif laporan: akun kas sales bertanda `custom_sfa_sales_person`; penerimaan 50.000
  (2 hari lalu) dan 20.000 (hari ini), setoran Internal Transfer 30.000 (kemarin) menghitung
  saldo awal 0, belum disetor 50.000 → 20.000 → 40.000, tanggal tertua 2 hari lalu, umur 0/1/2
  hari, total diterima 70.000, disetor 30.000, belum disetor 40.000.
- Negatif izin laporan: Sales User ditolak `PermissionError` saat menjalankan laporan.
- Uji konkurensi manual (dua proses `bench execute` terpisah pada faktur committed outstanding
  100.000, worker A menahan kunci 2 detik setelah validasi): worker A sukses membuat Payment
  Entry `ACC-PAY-2027-00001`; worker B menunggu 2,32 detik lalu ditolak
  `PaymentExceedsAvailableError` dengan pending 60.000, sisa 40.000, `error_code`
  `payment_exceeds_available`. Data uji dan probe sementara sudah dibersihkan.

Regresi: `test_canvass` 9 test lulus; `test_billing_supervision` 11 dari 12 lulus (satu
kegagalan baseline `test_supervision_summary_metrics` 300000 != 400000 sudah ada sejak audit).
Suite backend penuh: 110 test dijalankan, 106 lulus, 4 kegagalan/error baseline yang sama dengan
Tahap 0–2 (`test_supervision_summary_metrics`, `test_employee_checkin_permissions`,
`setUpClass test_stage6_monitoring`, `setUpClass test_stage4_antifraud`).

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (membuat custom field
   `Account-custom_sfa_sales_person`, mendaftarkan Script Report
   `SFA Sales TO Daily Deposit`, dan memperbarui workspace/sidebar `SFA Mobile`).
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi: custom field tampil di Account; laporan muncul di workspace/sidebar dan bisa
   dibuka role Accounts User/Sales Manager; buat pembayaran tunai sales lalu cek akun
   `Kas TO - <Sales Person>` terbentuk dan laporan menampilkan angkanya.

### Rollback

- Kode: revert perubahan Tahap 3 lalu `bench --site <site> migrate`. Hapus Script Report
  `SFA Sales TO Daily Deposit` dan custom field `Account-custom_sfa_sales_person` bila ingin
  bersih total (setelah backup); akun `Kas TO - <Sales Person>` yang sudah terpakai jangan
  dihapus bila memiliki mutasi.
- Data: restore backup site sebelum migrate bila ingin menghilangkan perubahan workspace/sidebar
  atau akun kas yang sempat dibuat otomatis.
- Antrean offline di HP yang tertahan `Perlu Review` karena `payment_exceeds_available` tetap
  aman di perangkat. Setelah rollback server lama menerima ulang pembayaran tersebut; jangan
  hapus antrean sebelum dipastikan tidak akan dipakai.

## Tahap 4 (baru) — kredit canvass, penerimaan tunai, dan review supervisor

Custom field baru pada `Sales Invoice` (module `SFA Mobile`):
- `custom_sfa_canvass_payment_type` (`Cash`/`Credit`) diperlukan karena ERPNext tidak punya
  penanda standar kredit vs tunai pada Sales Invoice; `due_date` saja tidak cukup untuk membedakan
  kredit jatuh tempo hari yang sama dan penjualan tunai.
- `custom_sfa_credit_flag`, `custom_sfa_split_invoice_flag`,
  `custom_sfa_split_invoice_total`, `custom_sfa_split_invoice_count`,
  `custom_sfa_requires_escalation`, `custom_sfa_escalation_reason` menyalin penanda risiko yang
  sudah dipakai Sales Order agar invoice canvass kredit dapat dilihat dan ditindaklanjuti
  supervisor di Desk tanpa DocType baru.

Setting baru `SFA Settings.canvass_cash_exempt_from_credit` (default 0):
- Bila aktif, Sales Invoice yang **sudah lunas tunai** dikecualikan dari perhitungan gabungan
  pisah nota. Server memverifikasi sendiri: `outstanding_amount <= 0.005`, ada alokasi Payment
  Entry `docstatus=1`, `payment_type=Receive`, party Customer, dengan Mode of Payment bertipe
  `Cash` (atau bernama `Cash`), dan total alokasi tunai >= grand total invoice. Label `Cash` dari
  HP saja tidak cukup; draft Payment Entry atau pembayaran non-tunai tidak dihitung.
- Invoice bertipe `Cash` yang belum lunas tetap mengikuti aturan kredit biasa. Pada transisi
  `Canvass Session` ke `Closed`/`Reconciled` (controller, baik lewat API maupun jalur server),
  server menolak bila masih ada invoice `Cash` yang belum diselesaikan dengan Payment Entry tunai
  submitted. Karena Payment Entry canvass baru hanya boleh dibuat saat sesi Open, uang tunai
  harus tercatat sebelum sesi ditutup.

Aturan invoice canvass kredit (`sfa_mobile/utils/canvass_credit.py`, hook
`Sales Invoice.validate` di `events.py`, juga dipanggil API/sync/REST/Desk):
- `canvass.invoice` menerima `payment_type` (`Credit` default, `Cash`; alias `kredit`/`tunai`).
  Tipe pembayaran menjadi bagian signature idempotensi UUID.
- Jatuh tempo dihitung server memakai mekanisme standar ERPNext: untuk `Credit`, template
  `Customer.payment_terms` dipasang sebagai `payment_terms_template` sehingga ERPNext menghitung
  `due_date` dari Payment Terms Template; tanpa template, jatuh tempo = tanggal posting. Untuk
  `Cash`, jatuh tempo = tanggal posting. Klien tidak dapat mengirim `due_date` sendiri.
- Limit piutang memakai total setelah pajak (Tahap 2) dan `get_credit_status`; karena invoice
  canvass langsung disubmit oleh Canvasser (bukan credit controller), limit terlampaui selalu
  ditolak sebelum insert dengan `CanvassCreditError.error_code = canvass_credit_blocked`, sejalan
  dengan pemeriksaan kredit standar ERPNext pada Sales Invoice. Overdue mengikuti
  `overdue_invoice_action` (Block menolak dengan error yang sama; Warn memberi flag eskalasi).
- Pisah nota menghitung gabungan Sales Order dan Sales Invoice customer/perusahaan yang sama
  dalam `split_invoice_window_hours` (exclude dokumen saat ini, retur, Ditolak, draft/submitted
  yang relevan, dan invoice tunai lunas bila setting aktif). Invoice yang tertaut ke Sales Order
  yang sudah dihitung tidak dihitung dua kali. Bila ditandai, invoice menyimpan jumlah dokumen,
  total gabungan, dan alasan `split_invoice`.

Nota offline yang ditolak:
- `sync.push` yang gagal untuk `canvass_invoice`/`canvass_return` membuat/menyimpan satu
  `Queue Action Log` dengan `action_type = Review` (deterministik dari tipe+UUID, idempoten),
  berisi payload lokal, alasan penolakan, user, dan waktu; Pengaturan setelah migrate menambah
  Notification dan Assignment Rule ke role Sales Manager untuk log `Review`.
- Flutter menandai entri outbox `canvass_invoice`/`canvass_return` yang mendapat status failed
  menjadi `review` (Perlu Review), menyimpan payload lokal, menghentikan retry otomatis, dan
  tidak menghapus entri. Pengguna tetap dapat **Kirim Ulang** manual.

### File berubah

- Baru: `sfa_mobile/utils/canvass_credit.py`.
- Diubah: `sfa_mobile/api/v1/canvass.py`, `sfa_mobile/api/v1/sync.py`,
  `sfa_mobile/api/v1/common.py`, `sfa_mobile/utils/order_guard.py`,
  `sfa_mobile/utils/canvass.py`, `sfa_mobile/utils/queue_actions.py`,
  `sfa_mobile/events.py`, `sfa_mobile/setup.py`, `sfa_mobile/utils/monitoring_setup.py`,
  `sfa_mobile/fixtures/custom_field.json`,
  `sfa_mobile/sfa_mobile/doctype/sfa_settings/sfa_settings.json`,
  `sfa_mobile/sfa_mobile/doctype/queue_action_log/queue_action_log.json`,
  `sfa_mobile/sfa_mobile/doctype/canvass_session/canvass_session.py`,
  `sfa_mobile/tests/test_canvass.py`.

### Test positif dan negatif

`sfa_mobile/tests/test_canvass.py` (14 test lulus di `dev-bench` site `site1.localhost`,
52,451 detik):
- Positif jatuh tempo: customer dengan Payment Terms Template 30 hari, invoice canvass kredit
  qty 2 × 10.000 → `due_date` = tanggal posting + 30 hari; `payment_type=Credit`, flag risiko 0.
- Negatif limit: customer limit 15.000, invoice kredit 20.000, `credit_limit_action=Block` →
  `CanvassCreditError` dengan `error_code=canvass_credit_blocked`, pesan `Limit piutang canvass`,
  0 Sales Invoice tersimpan, stok gudang kendaraan tidak berubah.
- Positif/negatif tunai: invoice `Cash` 20.000 berhasil dibuat dengan jatuh tempo hari posting,
  tetapi `session_close` ditolak sebelum ada Payment Entry tunai submitted; setelah draft
  Payment Entry dibuat, close tetap ditolak; setelah `Accounts User` submit Payment Entry,
  close berhasil dengan `cash_expected` 20.000 dan outstanding faktur 0.
- Positif setting pengecualian tunai lunas: dengan threshold pisah nota 25.000 dan invoice tunai
  20.000 yang sudah lunas, invoice kredit berikutnya 20.000 ditandai pisah nota
  (count 2, total 40.000) saat setting 0, dan tidak ditandai saat setting 1.
- Positif gabungan SO + SI: Sales Order 30.000 (draft) → invoice canvass kredit pertama 10.000
  tidak ditandai; invoice kedua 20.000 ditandai karena gabungan 60.000 melewati ambang 50.000,
  dengan `count=3`, `total=60.000`, `requires_escalation=1`, alasan berisi `split_invoice`.
- Negatif offline ditolak: `sync.push` invoice canvass kredit 20.000 melebihi limit 15.000 →
  hasil `failed`, `error_code=canvass_credit_blocked`, 0 Sales Invoice, 1 `Queue Action Log`
  `Review` berisi payload lokal dan alasan; replay operasi yang sama tetap 1 log (idempoten).

Regresi penuh backend: **115 test dijalankan, 111 lulus**, 4 kegagalan/error baseline yang sama
dengan Tahap 0–3 (`test_supervision_summary_metrics`, `test_employee_checkin_permissions`,
`setUpClass test_stage6_monitoring`, `setUpClass test_stage4_antifraud`). `test_queue_actions`
(5 test) tetap lulus dengan opsi `Review` baru.

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (menambah 7 custom field Sales Invoice,
   setting `canvass_cash_exempt_from_credit`, opsi `Review` pada Queue Action Log, serta
   Notification/Assignment Rule supervisor dari `after_migrate`). Di `dev-bench` site
   `site1.localhost` migrate selesai exit 0.
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi: field baru tampil di Sales Invoice, setting tampil di SFA Settings, opsi Review
   ada di Queue Action Log, Notification/Assignment Rule aktif, dan invoice canvass kredit
   menghitung jatuh tempo dari Payment Terms Template.

### Rollback

- Kode: revert perubahan Tahap 4 lalu `bench --site <site> migrate`. Custom field/opsi `Review`
  dapat dibiarkan atau dihapus setelah backup; antrean berstatus `review` di HP tetap aman dan
  dapat dikirim ulang manual setelah server lama terpasang.
- Data: restore backup site sebelum migrate bila ingin menghapus field/setting/log review yang
  sudah terlanjur dibuat. Jangan menghapus Payment Entry tunai yang sudah tercatat.

## Tahap 5 (baru) — satu kunjungan aktif dan penutupan supervisor

Aturan server:
- `sfa_mobile/utils/visit_guard.py`: `ensure_no_active_visit(user)` mengunci baris `tabUser`
  (`SELECT ... FOR UPDATE`) lalu membaca `Store Visit` berstatus `Checked In` untuk user tersebut
  dengan `FOR UPDATE`. Karena semua jalur check-in (API `visit.checkin`, `sync.push`, REST, dan
  Desk) melewati `StoreVisit.before_insert`, check-in kedua ditolak dengan `ValidationError`
  yang menyebut nomor kunjungan aktif, outlet, dan instruksi check-out atau minta Sales Manager
  menutup kunjungan. Replay UUID yang sama tetap mengembalikan `status=exists` tanpa membuat
  kunjungan baru. Penguncian baris User membuat dua request check-in bersamaan diproses berurutan
  sehingga hanya satu yang berhasil.
- `sfa_mobile/sfa_mobile/doctype/store_visit/store_visit.py`: aksi server baru `force_close`
  hanya untuk `Sales Manager`/`System Manager`, wajib alasan (maksimal 500 karakter), mengisi
  `force_closed`, `force_close_reason`, `force_closed_by`, `force_closed_at`, `checkout_time`,
  menghitung `duration_minutes`, mengosongkan koordinat/foto/device time check-out, dan menambah
  `force_closed` ke `review_reasons`. Jalur simpan langsung tetap ditolak (`sfa_store_visit_action`
  harus `checkin`/`checkout`/`force_close`).
- `sfa_mobile/api/v1/visit.py`: field penutupan supervisor ditambahkan ke respons detail/daftar;
  endpoint whitelisted `force_close(name, reason)` memeriksa role, scope Sales Person, alasan,
  mengunci user lalu `Store Visit` (`for_update`), idempoten (`exists`) untuk kunjungan yang sudah
  ditutup supervisor, dan menulis `Comment` audit berisi email penutup dan alasan.
- `sfa_mobile/sfa_mobile/doctype/store_visit/store_visit.js`: tombol Desk
  **Tutup Kunjungan (Lupa Check-out)** muncul untuk Sales Manager/System Manager saat kunjungan
  berstatus `Checked In`; meminta alasan lalu memanggil `sfa_mobile.api.v1.visit.force_close`.
- Custom field baru pada DocType `Store Visit` yang sudah ada: `force_closed`,
  `force_close_reason`, `force_closed_by`, `force_closed_at` (bagian
  `section_supervisor_close`). Diperlukan karena ERPNext/HRMS tidak menyediakan jejak audit
  penutupan paksa kunjungan laporan lapangan.

### File berubah

- Baru: `sfa_mobile/utils/visit_guard.py`,
  `sfa_mobile/sfa_mobile/doctype/store_visit/store_visit.js`.
- Diubah: `sfa_mobile/api/v1/visit.py`,
  `sfa_mobile/sfa_mobile/doctype/store_visit/store_visit.py`,
  `sfa_mobile/sfa_mobile/doctype/store_visit/store_visit.json`,
  `sfa_mobile/tests/test_visit_api.py`, `sfa_mobile/tests/test_field_audit.py`,
  `sfa_mobile/tests/base.py`.

### Test positif dan negatif

`sfa_mobile/tests/test_visit_api.py` (8 test lulus di `dev-bench` site `site1.localhost`,
28,406 detik):
- Positif/negatif check-in aktif: check-in pertama berhasil `Checked In`; check-in outlet lain
  oleh sales yang sama ditolak `ValidationError` dengan pesan memuat `SV-2027-...` dan
  `Sales Manager`; kirim ulang UUID yang sama mengembalikan `status=exists` dengan nama kunjungan
  yang sama.
- Negatif izin `force_close`: Sales User ditolak `PermissionError`; Sales Manager wajib alasan
  (alasan spasi ditolak `ValidationError`); Sales Manager di luar scope Sales Person ditolak
  `PermissionError`.
- Positif `force_close`: Sales Manager scope berhasil menutup kunjungan; respons `Completed`,
  `force_closed=1`, alasan tersimpan, `force_closed_by` = email manager, `force_closed_at` dan
  `checkout_time` terisi, `duration_minutes >= 0`, `review_reasons` memuat `force_closed`,
  koordinat check-out kosong, dan `Comment` audit memuat email manager serta alasan. Panggilan
  ulang mengembalikan `status=exists`; check-in baru setelah penutupan berhasil.
- Regresi `test_checkin_idempotent_and_mock_block` melakukan check-out lebih dulu sebelum menguji
  blokir lokasi palsu agar yang diuji benar-benar aturan mock, bukan aturan kunjungan aktif.

`sfa_mobile/tests/test_field_audit.py` (7 test lulus, 32,296 detik): alur uji flag review
disesuaikan agar menutup kunjungan melalui check-out sebelum check-in berikutnya; seluruh
assertion flag luar radius, tanpa koordinat, foto, dan check-out tetap lulus.

Uji konkurensi manual (dua proses Python terpisah, masing-masing koneksi DB sendiri pada site
`site1.localhost`, user sales yang sama, mulai serentak, worker A menahan transaksi 2 detik
setelah validasi): worker A sukses membuat `SV-2027-00001` selesai dalam 3,631 detik; worker B
menunggu lalu ditolak `ValidationError` `Masih ada kunjungan berstatus Checked In:
SV-2027-00001 ...` selesai dalam 3,712 detik. Query DB menunjukkan tepat 1 baris `Store Visit`
(`Checked In`) untuk user tersebut. Data dan skrip probe sementara sudah dibersihkan.

Regresi dan suite penuh backend: **116 test dijalankan, 112 lulus**, 4 kegagalan/error baseline
yang sama dengan Tahap 0–4 (`test_supervision_summary_metrics`,
`test_employee_checkin_permissions`, `setUpClass test_stage6_monitoring`,
`setUpClass test_stage4_antifraud`). Validasi Flutter: `flutter analyze` bersih dan **158 test
Flutter lulus**; detail ada di README Flutter.

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (menambah field `force_closed`,
   `force_close_reason`, `force_closed_by`, `force_closed_at` beserta section/column pada
   DocType `Store Visit`, dan memuat `store_visit.js`). Di `dev-bench` site `site1.localhost`
   migrate selesai exit 0.
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi: field penutupan tampil di form Store Visit; tombol
   **Tutup Kunjungan (Lupa Check-out)** muncul untuk Sales Manager/System Manager pada kunjungan
   `Checked In`; check-in kedua ditolak; `force_close` mengisi field audit dan Comment.

### Rollback

- Kode: revert perubahan Tahap 5 lalu `bench --site <site> migrate`. Kolom baru pada tabel
  `tabStore Visit` boleh dibiarkan (kode lama mengabaikannya); bila ingin bersih total, restore
  backup site sebelum migrate.
- Data: kunjungan yang sudah ditutup supervisor tetap berstatus `Completed` dan menyimpan jejak
  audit; tidak perlu diubah. Antrean offline HP yang tertahan berstatus `pending` dengan pesan
  `Ditahan:` tetap aman dan dapat diproses ulang setelah server lama terpasang. Jangan hapus
  antrean sebelum dipastikan kosong.

## Approval Desk: geo-tag, outlet baru, dan rekonsiliasi canvass

Semua aksi memakai ulang endpoint dan validasi yang sudah ada; tidak ada DocType atau custom field baru.

### Perubahan

- **Geo Tag Request**
  - `status` di `geo_tag_request.json` dibuat `read_only`.
  - `GeoTagRequest._server_action()` membaca `frappe.flags.sfa_geo_tag_request_action`.
    Perubahan `status`, `reviewed_by`, `reviewed_at`, atau `review_notes` tanpa aksi
    `review` ditolak dengan `PermissionError` (berlaku untuk form, REST, dan `set_value`).
  - `review_geo_tag` membungkus `req.save()` dengan
    `sfa_server_action("geo_tag_request", "review")`.
  - `geo_tag_request.js` baru: tombol **Setujui** dan **Tolak** saat status `Pending` untuk
    Sales Manager/Administrator, dialog `review_notes`, serta tampilan koordinat lama Customer,
    koordinat baru, jarak, dan alasan review sebelum keputusan.
- **Outlet Request (NOO)**
  - `status` di `outlet_request.json` dibuat `read_only`.
  - `OutletRequest._server_action()` membaca `frappe.flags.sfa_outlet_request_action`.
    Perubahan `status`, `reviewed_by`, `reviewed_at`, `review_notes`, `customer`, `address`,
    atau `contact` tanpa aksi `review` ditolak dengan `PermissionError`.
  - `review_request` membungkus `req.save()` dengan
    `sfa_server_action("outlet_request", "review")`; Customer, Address, dan Contact tetap
    dibuat oleh logika yang sudah ada.
  - `outlet_request.js` baru: tombol **Setujui** dan **Tolak** saat status `Pending` untuk
    Sales Manager/Administrator, dialog `review_notes`, link Customer/Address/Contact setelah
    Approved, dan peringatan `review_reasons` bila `review_required`.
- **Canvass Session**
  - Pengecekan rekonsiliasi direfaktori ke `_load_reconcilable_session` dan `_reconcile_state`
    di `api/v1/canvass.py`; `session_reconcile` memakai helper yang sama.
  - Endpoint Desk-only baru `session_reconcile_preview(name)` (role `Accounts User`) yang
    mengembalikan kas seharusnya, setoran, selisih, draft invoice/retur/pembayaran, sisa stok
    gudang kendaraan, dan flag `ready` tanpa mengubah status sesi. Endpoint ditambahkan ke
    `MOBILE_DESK_ONLY_PATHS`.
  - `canvass_session.js` baru: tombol **Rekonsiliasi** saat status `Closed` untuk
    Accounts User/Administrator (disembunyikan untuk pembuat sesi), menampilkan preview sebelum
    konfirmasi lalu memanggil `session_reconcile`; server tetap menolak pembuat sesi, role salah,
    draft, selisih, dan stok tersisa.
- **Pemeriksaan data lama**
  - Endpoint read-only Desk-only `geo_tag_coordinate_mismatches()` (Sales Manager/System Manager,
    dibatasi User Permission Sales Person untuk non-System Manager) memilih hanya Geo Tag Request
    `Approved` terbaru per Customer berdasarkan `creation desc, name desc`, lalu membandingkan
    koordinatnya dengan Customer. Endpoint ditambahkan ke `MOBILE_DESK_ONLY_PATHS`.
  - Hasil pemeriksaan pada `site1.localhost` (2027-01-01): **0 mismatch** (`count: 0`,
    `mismatches: []`). Tidak ada data yang diubah.

### File berubah

- Baru: `sfa_mobile/sfa_mobile/doctype/geo_tag_request/geo_tag_request.js`,
  `sfa_mobile/sfa_mobile/doctype/outlet_request/outlet_request.js`,
  `sfa_mobile/sfa_mobile/doctype/canvass_session/canvass_session.js`.
- Diubah: `sfa_mobile/sfa_mobile/doctype/geo_tag_request/geo_tag_request.py`,
  `sfa_mobile/sfa_mobile/doctype/geo_tag_request/geo_tag_request.json`,
  `sfa_mobile/sfa_mobile/doctype/outlet_request/outlet_request.py`,
  `sfa_mobile/sfa_mobile/doctype/outlet_request/outlet_request.json`,
  `sfa_mobile/api/v1/outlet.py`, `sfa_mobile/api/v1/canvass.py`,
  `sfa_mobile/utils/security.py`, `sfa_mobile/tests/test_outlet_api.py`,
  `sfa_mobile/tests/test_canvass.py`, `sfa_mobile/tests/test_field_readiness.py`.

### Test

- `test_outlet_api`: **9 test lulus** (18,383 detik), termasuk penolakan perubahan status
  langsung lewat `doc.save()`/`set_value` untuk geo-tag dan outlet request, serta pemeriksaan
  mismatch read-only yang memilih request Approved terbaru.
- `test_field_readiness`: **7 test lulus** (11,833 detik); token mobile ditolak untuk
  `review_geo_tag`, `review_request`, `session_reconcile`,
  `session_reconcile_preview`, dan `geo_tag_coordinate_mismatches`.
- `test_canvass`: **15 test lulus** (47,512 detik), termasuk preview kas/draft/stok dan
  penolakan rekonsiliasi oleh pembuat sesi/role salah.
- Sintaks ketiga file JS lolos `node --check`.
- Suite backend penuh: **119 test dijalankan, 115 lulus**, 4 kegagalan/error baseline yang sama
  (`test_supervision_summary_metrics`, `test_employee_checkin_permissions`,
  `setUpClass test_stage6_monitoring`, `setUpClass test_stage4_antifraud`).

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (memperbarui properti `read_only` field
   `status` pada DocType Geo Tag Request dan Outlet Request, serta memuat file JS form).
   Di `dev-bench` site `site1.localhost` migrate selesai exit 0.
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi: status form read-only; tombol Setujui/Tolak muncul untuk Sales Manager pada
   dokumen Pending; tombol Rekonsiliasi muncul untuk Accounts User pada sesi Closed.

### Rollback

- Kode: revert perubahan ini lalu `bench --site <site> migrate`; properti `read_only` status
  kembali ke kondisi sebelumnya dan file JS baru tidak lagi dimuat. Tidak ada kolom/tabel baru
  yang perlu dihapus.
- Data: tidak ada migration data. Dokumen yang sudah direview tetap menyimpan `reviewed_by`,
  `reviewed_at`, `review_notes`, dan status hasil API. Pemeriksaan mismatch hanya read-only.

## Radius dan selfie absensi (Tahap 1)

Aturan absensi kini memakai Shift Location/Shift Assignment HRMS, validasi radius, dan selfie privat.
Tidak ada DocType baru; core Frappe/ERPNext/HRMS tidak diubah.

### Perubahan

- **HRMS Shift Location/Shift Assignment**
  - `utils/hrms.py`: `resolve_attendance_shift_location(employee, at_time)` membaca `Shift
    Assignment` aktif submitted milik karyawan (mengutamakan yang memiliki `shift_location`).
    Bila tidak ada, fallback ke setting `SFA Settings.attendance_default_shift_location`.
  - `ensure_shift_assignment` tetap mengembalikan assignment HR yang sudah aktif tanpa menimpa
    atau mengubahnya. Assignment fallback `SFA Field` yang dibuat otomatis mengisi
    `shift_location` dari setting default bila tersedia.
  - `Employee.custom_sfa_allow_outside_radius` (Check) memberi pengecualian per karyawan.
- **Validasi radius**
  - `utils/attendance.py`: `evaluate_attendance_radius` menghitung jarak haversine ke
    `Shift Location` (radius > 0 dan koordinat valid). Karyawan dengan pengecualian tidak dicek.
  - `SFA Settings.attendance_radius_action` (`Block` default atau `Warn`):
    - `Block`: absensi di luar radius ditolak `ValidationError` dengan jarak dan radius aktual.
    - `Warn`: absensi tetap tersimpan dan `Employee Checkin.custom_sfa_outside_radius` diisi `1`.
  - Validasi dijalankan di `events.employee_checkin_before_insert` sehingga berlaku untuk
    `attendance.checkin`/`attendance.checkout`, `sync.push`, REST/Desk untuk role SFA, baik
    absen masuk maupun pulang.
  - Catatan HRMS: validasi radius bawaan HRMS hanya berjalan bila
    `HR Settings.allow_geolocation_tracking` aktif dan hanya mode Block. Validasi SFA membaca
    data HRMS yang sama untuk mendukung mode Warn dan pengecualian per karyawan; jangan aktifkan
    `allow_geolocation_tracking` bersamaan dengan mode Warn.
- **Selfie privat**
  - `api/v1/attendance.py`: `checkin`/`checkout` menerima parameter `photo`; respons menyertakan
    `custom_sfa_photo`, `custom_sfa_outside_radius`, dan `outside_radius`; `history` memuat field
    foto dan flag radius.
  - `events.employee_checkin_before_insert` memanggil `validate_photo(..., required=True,
    label="Selfie absensi")`: wajib `/private/files/`, File privat, milik user, belum terpakai,
    dan belum dilampirkan ke dokumen lain.
  - `utils/field_guard.py`: `PHOTO_USAGE_FIELDS` menambahkan Employee Checkin `custom_sfa_photo`
    sehingga foto tidak dapat dipakai ulang.
- **Custom field baru**
  - `Employee Checkin.custom_sfa_photo` (Attach Image) — HRMS Employee Checkin tidak memiliki
    field foto/selfie.
  - `Employee Checkin.custom_sfa_outside_radius` (Check, read-only) — merekam hasil mode Warn;
    HRMS hanya punya error block tanpa status peringatan.
  - `Employee.custom_sfa_allow_outside_radius` (Check) — pengecualian radius per karyawan;
    HRMS tidak menyediakan field pengecualian per karyawan.
- **Setting dan versi**
  - `SFA Settings`: `attendance_radius_action` (`Block\nWarn`, default `Block`) dan
    `attendance_default_shift_location` (Link `Shift Location`), keduanya diekspos di
    `auth.app_config` lewat `SAFE_SETTINGS_FIELDS`.
  - `min_app_version` default baru `1.1.2`; `ensure_settings` saat migrate mengubah nilai lama
    `1.0.0` menjadi `1.1.2`. Aplikasi lama mendapat pesan penolakan versi yang jelas dari
    `validate_sfa_mobile_request`.

### File berubah

- Diubah: `sfa_mobile/utils/hrms.py`, `sfa_mobile/utils/attendance.py`,
  `sfa_mobile/utils/field_guard.py`, `sfa_mobile/events.py`,
  `sfa_mobile/api/v1/attendance.py`, `sfa_mobile/api/v1/common.py`, `sfa_mobile/setup.py`,
  `sfa_mobile/sfa_mobile/doctype/sfa_settings/sfa_settings.json`,
  `sfa_mobile/fixtures/custom_field.json`,
  `sfa_mobile/tests/test_attendance_location_sync.py`,
  `sfa_mobile/tests/test_field_readiness.py`, `sfa_mobile/tests/test_stage6_monitoring.py`.

### Test positif dan negatif

`sfa_mobile/tests/test_attendance_location_sync.py` (11 test lulus di `dev-bench` site
`site1.localhost`, sekitar 50 detik pada run terakhir):
- Positif: check-in/check-out dengan selfie privat valid berhasil; radius dalam lokasi berhasil;
  mode `Warn` di luar radius berhasil dengan `custom_sfa_outside_radius=1` untuk check-in dan
  check-out; karyawan dengan `custom_sfa_allow_outside_radius=1` lolos mode Block; `sync.push`
  offline dengan foto dan radius Warn berhasil; assignment HR dengan `shift_location` tidak
  tertimpa dan assignment fallback memakai default Shift Location.
- Negatif: tanpa selfie ditolak dengan pesan `Selfie absensi wajib diisi.`; file publik ditolak;
  file milik user lain ditolak `PermissionError`; file yang sudah dipakai ditolak; radius Block
  menolak check-in dan check-out di luar radius; `sync.push` tanpa foto gagal dengan jumlah
  Employee Checkin tetap 0.

`sfa_mobile/tests/test_field_readiness.py` (7 test lulus, 16,865 detik) setelah header uji
memakai versi `1.1.2`; penolakan versi lama tetap diuji dengan `min_app_version=1.2.0`.

Validasi Flutter (lihat README Flutter): `flutter analyze` bersih dan **160 test
Flutter lulus** (`flutter test`). Regresi penuh backend: **123 test dijalankan, 119 lulus**, 4
kegagalan/error baseline yang sama dengan Tahap 0–4 (`test_supervision_summary_metrics`,
`test_employee_checkin_permissions`, `setUpClass test_stage6_monitoring`,
`setUpClass test_stage4_antifraud`); tidak ada kegagalan baru.

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (memuat 3 custom field baru, 2 field setting
   baru, default `min_app_version=1.1.2`, dan `ensure_settings` memperbarui versi minimum lama
   `1.0.0`). Di `dev-bench` site `site1.localhost` migrate selesai exit 0.
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Konfigurasi HR: buat `Shift Location` berisi koordinat dan `checkin_radius`, lalu tugaskan ke
   karyawan lewat `Shift Assignment` (atau isi `attendance_default_shift_location`). Atur
   `attendance_radius_action` ke `Block`/`Warn`; centang `Employee.custom_sfa_allow_outside_radius`
   hanya untuk sales lapangan yang dikecualikan.
5. Verifikasi: form Employee Checkin menampilkan field foto/outside radius; Employee menampilkan
   field pengecualian; `auth.app_config` memuat setting baru; absen tanpa foto ditolak, di luar
   radius mengikuti Block/Warn.

### Rollback

- Kode: revert perubahan Tahap 1 lalu `bench --site <site> migrate`. Custom field/kolom baru
  boleh dibiarkan (kode lama mengabaikannya), atau restore backup site bila ingin bersih total.
  Kembalikan `SFA Settings.min_app_version` ke versi sebelumnya bila aplikasi lama harus tetap
  dapat digunakan.
- Data: Employee Checkin yang sudah tercatat menyimpan foto/flag radius; jangan hapus. Antrean
  offline lama yang belum memiliki foto tidak dihapus; saat dikirim akan gagal dengan pesan
  `Selfie absensi wajib diisi.` dan tetap dapat di-retry/review setelah aplikasi diperbarui.
  Antrean baru menyimpan `photoBytes` di outbox dan foto diunggah sebelum absensi dikirim.

## Bukti transfer non-tunai (Tahap 2)

Pembayaran dengan Mode of Payment bertipe selain Cash wajib menyertakan foto bukti transfer privat.
Tidak ada DocType baru; core tidak diubah.

### Perubahan

- **Custom field**: `Payment Entry.custom_sfa_transfer_proof` (Attach Image, `no_copy`) dan
  `PHOTO_USAGE_FIELDS` Payment Entry agar File bukti tidak dapat dipakai ulang.
- `utils/billing_guard.py`:
  - `requires_transfer_proof(mode_of_payment)` memakai `is_cash_mode` (hanya tipe `Cash` yang
    dikecualikan).
  - `validate_payment_transfer_proof_input` memakai `validate_photo` (File privat, milik user,
    belum terpakai dan belum dilampirkan) untuk validasi awal.
  - `attach_transfer_proof` menautkan File ke Payment Entry (`attached_to_doctype=Payment Entry`,
    `attached_to_name=<PE>`, `is_private=1`).
  - `validate_payment_entry_transfer_proof` dipakai hook validasi dan before_submit; menolak
    Payment Entry SFA non-tunai tanpa bukti, file publik, file dokumen lain, dan saat submit
    mewajibkan File sudah terlampir pada Payment Entry tersebut.
- `api/v1/billing.py`:
  - `payment_draft` menerima `transfer_proof` (alias `photo` untuk antrean offline), memvalidasi
    bukti sebelum membuat draft, menolak idempotensi UUID sama tanpa membuat duplikat, menyertakan
    bukti pada signature idempotensi, menyimpan field pada Payment Entry, lalu melampirkan File.
  - `PAYMENT_FIELDS` memuat `custom_sfa_transfer_proof`.
- `api/v1/canvass.py`: `payment` meneruskan `transfer_proof`/`photo` ke `billing.payment_draft`.
- `events.py`: `payment_entry_validate` memvalidasi bukti untuk draft/insert SFA; hook baru
  `payment_entry_before_submit` memastikan bukti terlampir saat submit (termasuk submit dari
  Desk/REST/sync).
- `sync.push`: operasi `payment_entry_draft` dan `canvass_payment` menerima field `transfer_proof`
  atau `photo`; validasi server yang sama berlaku. Tidak ada perubahan kontrak endpoint Flutter.

### File berubah

- Diubah: `sfa_mobile/utils/billing_guard.py`, `sfa_mobile/utils/field_guard.py`,
  `sfa_mobile/api/v1/billing.py`, `sfa_mobile/api/v1/canvass.py`, `sfa_mobile/events.py`,
  `sfa_mobile/hooks.py`, `sfa_mobile/fixtures/custom_field.json`,
  `sfa_mobile/tests/test_payment_limits.py`, `sfa_mobile/tests/test_canvass.py`.

### Test positif dan negatif

`sfa_mobile/tests/test_payment_limits.py` (7 test lulus, 47,333 detik):
- Positif: Cash tanpa bukti berhasil; non-tunai dengan File privat milik user berhasil, respons
  memuat `custom_sfa_transfer_proof`, File `is_private=1` dengan `attached_to_doctype=Payment Entry`
  dan `attached_to_name` draft, retry UUID sama mengembalikan `exists` tanpa duplikat; `sync.push`
  dengan field `photo` berhasil; submit Payment Entry non-tunai dengan bukti terlampir berhasil.
- Negatif: non-tunai tanpa bukti ditolak `Foto bukti transfer wajib diisi.`; file publik ditolak
  `File privat`; file milik sales lain ditolak `PermissionError`; `sync.push` tanpa foto gagal;
  submit draft yang bukti/lampirannya dihapus ditolak dan `docstatus` tetap 0.

`sfa_mobile/tests/test_canvass.py` (16 test lulus, 61,574 detik): positif pembayaran canvass
non-tunai dengan bukti, File terlampir dan submit berhasil; `sync.push` `canvass_payment` dengan
foto berhasil; negatif tanpa bukti ditolak `Foto bukti transfer wajib diisi.`.

### `bench migrate`

1. Backup site: `bench --site <site> backup --with-files`.
2. Deploy kode lalu `bench --site <site> migrate` (menambah custom field
   `Payment Entry.custom_sfa_transfer_proof`). Di `dev-bench` site `site1.localhost` migrate
   selesai exit 0.
3. `bench --site <site> clear-cache`, restart web/worker/RQ.
4. Verifikasi: form Payment Entry menampilkan field bukti transfer; pembayaran Cash tanpa bukti
   tetap bisa; non-tunai tanpa bukti ditolak di API dan `sync.push`; submit non-tunai SFA tanpa
   lampiran ditolak.

### Rollback

- Kode: revert perubahan Tahap 2 lalu `bench --site <site> migrate`. Custom field boleh dibiarkan
  atau restore backup site bila ingin bersih total.
- Data: Payment Entry yang sudah memiliki bukti tetap aman; draft non-tunai lama yang belum punya
  bukti tidak dihapus dan akan ditolak saat submit sampai dilengkapi bukti. Antrean offline HP
  yang berisi `photoBytes` tidak dihapus; setelah server lama terpasang, kirim ulang tetap dapat
  diproses.

## Status pengajuan NOO dan geo-tag di HP (Tahap 3)

Tidak ada perubahan kode produksi backend pada tahap ini; endpoint `outlet.request_list`,
`outlet.geo_tag_list`, dan operasi `sync.push` untuk `outlet_request`/`geo_tag` sudah tersedia dan
dipakai ulang. Perubahan backend hanya penambahan test cakupan/status dan sinkron offline.

### Test positif dan negatif

`sfa_mobile/tests/test_outlet_api.py` (11 test lulus, 34,678 detik):
- Positif: `request_list`/`geo_tag_list` untuk sales hanya mengembalikan pengajuan miliknya
  (NOO dan geo-tag sales lain tidak terlihat, `geo_tag_detail` milik sales lain ditolak
  `PermissionError`); filter `status=Pending`/`Approved` berjalan; field `review_notes` tersedia
  untuk layar HP; Sales Manager dalam scope melihat pengajuan tim; `sync.push` dua operasi offline
  `outlet_request` dan `geo_tag` dengan foto privat berhasil membuat dokumen `Pending`, replay
  UUID sama mengembalikan `exists` tanpa duplikat.
- Negatif: akses detail geo-tag milik sales lain ditolak (di atas); validasi duplikat/scope
  pengajuan yang sudah ada tetap lulus.

Regresi penuh backend setelah Tahap 2–3: **129 test dijalankan, 125 lulus**, 4 kegagalan/error
baseline yang sama (`test_supervision_summary_metrics`, `test_employee_checkin_permissions`,
`setUpClass test_stage6_monitoring`, `setUpClass test_stage4_antifraud`); tidak ada kegagalan baru.

### `bench migrate`

Tidak ada migrasi skema/data baru untuk Tahap 3. `bench migrate` tidak diperlukan bila Tahap 2
sudah dijalankan. Verifikasi: panggil `outlet.request_list`/`outlet.geo_tag_list` dari aplikasi
versi `1.1.2` dan pastikan pengajuan sales lain tidak muncul.

### Rollback

- Kode: revert perubahan test Tahap 3 (backend tidak mengubah perilaku produksi).
- Data: tidak ada data yang dibuat oleh layar status; antrean offline NOO/geo-tag di HP tetap
  berada di perangkat dan dapat dikirim ulang setelah server lama terpasang.

## Perbaikan antrean, paginasi, waktu, dan outlet nonaktif

Perubahan skema: field `Store Visit.device_duration_minutes`, field `SFA Settings.visit_duration_mismatch_minutes`, dan Custom Field Employee Checkin (`custom_sfa_device_time`, `custom_sfa_server_time`, `custom_sfa_time_skew_seconds`, `custom_sfa_time_skew_flagged`, `custom_sfa_late_sync`, `custom_sfa_review_required`, `custom_sfa_review_reasons`). Jalankan `bench --site <site> migrate` setelah update.

- `sync.pull` menerima `customer_cursor`/`item_cursor` dengan urutan stabil `modified + name`, mengembalikan `has_more`, `customers_has_more`, `items_has_more`, `next_customer_cursor`, `next_item_cursor`. Halaman outlet = `sync_page_size` (maks 1000), halaman item = 1000. Halaman pertama tetap membawa master lain sehingga aplikasi versi lama tetap berfungsi.
- `sync.pull` mengirim `inactive_customers` (outlet disabled, territory di luar cakupan, atau outlet yang pindah sales person sehingga tidak lagi dalam izin) pada setiap halaman; field user tanpa User Permission Sales Person tetap menerima outlet nonaktif sesuai izinnya.
- `sync.pull` menerima `include_extras` opsional: `true` mengirim ulang gudang, pricing rule, order terbaru, item nonaktif, territory, customer group, dan price list pada halaman lanjutan/resume; tanpa parameter tetap berperilaku lama (extras hanya halaman pertama) untuk aplikasi versi lama. `stock_snapshot` dikirim untuk item di setiap halaman.
- Penolakan permanen transaksi offline (pembayaran, invoice/retur/payment canvass, kunjungan, absensi) dicatat ke `Queue Action Log` (`Review`) beserta payload dan alasan; penolakan sementara seperti kunjungan aktif tidak dicatat. Sales Manager atau Accounts User memutuskan di Desk dengan `Ditolak`/`Sudah Dicatat`, wajib nomor dokumen dan alasan, keputusan final, dan pembuat transaksi tidak dapat memutuskan miliknya. `sync.pull` mengirim `queue_decisions` milik user pada extras untuk diarsipkan aplikasi.
- `Canvass Session` memiliki aksi `canvass.session_late_deposit` untuk sesi `Closed` oleh Accounts User bukan pembuat sesi: menambah baris `Canvass Deposit` baru (tanggal, pencatat, referensi, alasan) tanpa mengubah/menghapus baris lama, menghitung ulang `deposited_amount`/`variance_amount`, idempotent dengan `uuid`, dan setoran berlebih hanya dilaporkan (`overpaid`, `requires_decision`) tanpa membuat jurnal. Jalankan `bench --site <site> migrate` untuk field baru `Canvass Deposit` dan `Queue Action Log`.
- `Store Visit`: `checkin_time`/`checkout_time` tetap waktu server; `device_duration_minutes` dihitung dari waktu perangkat; review `duration_mismatch` bila selisih durasi server vs perangkat melebihi `visit_duration_mismatch_minutes` (default 15). Laporan **SFA Visit Review**, `visit.detail`, dan `supervision.visits` menampilkan kedua durasi.
- `Employee Checkin`: absensi offline tetap memakai jam perangkat; selisih waktu dan late sync dicatat serta ditandai review memakai `device_time_skew_minutes`/`late_sync_minutes`; waktu perangkat di depan server melebihi `device_time_skew_minutes` ditolak.

## Perbaikan batch lanjutan: keputusan antrean final, bukti outlet, log lokasi, setoran susulan Desk, cakupan laporan

Perubahan skema: field `Queue Action Log.review_closed` dan `review_closed_at`; field `Outlet Request.evidence_change_log` dan `Geo Tag Request.evidence_change_log`. Jalankan `bench --site <site> migrate` setelah update (di dev-bench field sudah diterapkan lewat `frappe.reload_doc`).

- `sync.push` dan endpoint online memeriksa `Queue Action Log` lebih dulu: operasi yang sudah diputuskan final (`Ditolak`/`Sudah Dicatat`) tidak dieksekusi dan keputusannya dikembalikan ke aplikasi (`status=failed`, `error_code=queue_decision_final`, `data.queue_decision`). Operasi yang berhasil pada kirim ulang menutup log `Review` (`review_closed=1`) sehingga tidak dapat diputuskan lagi; keputusan dan push bersamaan dikunci dengan row lock.
- `Outlet Request` dan `Geo Tag Request`: data bukti (nama/telepon prospek, koordinat, akurasi, foto) tidak dapat diubah pengaju setelah dibuat lewat Desk maupun REST. Koreksi hanya oleh Sales Manager/System Manager dengan validasi ulang (koordinat, akurasi, mock, foto, duplikat) dan riwayat perubahan (`Version` + `evidence_change_log`). Approve/reject tetap berjalan.
- `Location Log`: `employee` dan `sales_person` diisi atau diverifikasi server dari Employee/Sales Person milik user log; nilai berbeda ditolak. `server_time` selalu waktu server saat dibuat dan tidak berubah setelah tersimpan. `location.push` tetap berjalan dan idempotent per `point_uuid`.
- `Canvass Session` (Desk): tombol **Setoran Susulan** pada sesi `Closed` untuk Accounts User/Administrator yang bukan pemilik sesi, memanggil `canvass.session_late_deposit`. Form berisi mode pembayaran, jumlah, referensi, dan alasan; uuid idempotent dan guard klik ganda mencegah setoran ganda; kelebihan setor ditampilkan sebagai hal yang perlu diputuskan.
- Semua laporan SFA (`SFA Daily Deposit`, `SFA Receivable Confirmation`, `SFA Sales TO Daily Deposit`, `SFA Sales Performance`, `SFA Supervision Alerts`, `SFA Visit Review`) dibatasi User Permission Company dan Sales Person. Sales Manager tetap dibatasi User Permission Sales Person pada subtree timnya; User Permission Company yang ada membatasi query dan menolak company di luar izin; role lain tanpa User Permission Sales Person mengikuti perilaku API yang ada.
- Test: `sfa_mobile/tests/test_canvass_session_ui.js` (Node, 4 test lulus), `test_queue_actions`, `test_canvass`, `test_outlet_api`, `test_attendance_location_sync`, `test_stage4_antifraud`, `test_payment_limits`, `test_field_audit`, `test_billing_supervision`.
- Verifikasi: modul backend terkait lulus. Regresi penuh backend: 173 test dijalankan, 171 lulus; 2 kegagalan baseline yang sama sebelum batch ini (`setUpClass test_stage6_monitoring` fixture `vehicle_warehouse` kosong dan `test_employee_checkin_permissions` izin delete Employee Checkin).

## Verifikasi prarilis: perbaikan hasil uji

Dijalankan di `dev-bench` site `kebun-sawit.localhost` (MariaDB `REPEATABLE-READ`), backup `bench --site kebun-sawit.localhost backup --with-files` sebelum migrate:

- `setup.py`: `_ensure_workflow` mencari workflow berdasarkan `workflow_name` lalu mengaktifkannya kembali; sebelumnya workflow SFA yang nonaktif saat ada workflow lain aktif memicu `DuplicateEntryError` pada `bench migrate`. `apply_role_permissions` menambah Custom DocPerm `Expense Claim` Sales Manager permlevel 1 read/write; Custom DocPerm role `Employee` pada `Employee Checkin` dicabut write/delete agar role Employee yang otomatis diberikan ERPNext tidak membuka akses ubah/hapus absensi bagi Sales User/Canvasser.
- `events.py`/`hooks.py`: hook `has_permission` dan validasi `Expense Claim` menolak perubahan `approval_status` oleh non-approver (termasuk jalur `ignore_permissions`); hook `has_permission` Expense Claim digabung dengan hook Sales Team yang sudah ada.
- `utils/monitoring_setup.py`: tuple `required_fields` satu elemen diperbaiki (tiga Assignment Rule sebelumnya dilewati) dan kondisi Assignment Rule memakai nama field tanpa prefiks `doc.` sesuai evaluator Frappe v16.
- `utils/queue_actions.py` dan `Queue Action Log`: setelah baris dikunci, `decision` dan `review_closed` dibaca dari query `FOR UPDATE` (bukan SELECT snapshot) karena koneksi memakai `REPEATABLE-READ`; test dua koneksi ada di `tests/test_queue_actions.py`.
- Test Tahap 6: fixture membuat Warehouse tipe `Vehicle`, menetapkan flag split invoice secara eksplisit, dan memakai `as_dict()` untuk `safe_eval`/`apply_assign`.
- Verifikasi: `bench --site kebun-sawit.localhost migrate` exit 0; `bench --site kebun-sawit.localhost run-tests --app sfa_mobile --skip-before-tests` **182 test lulus, 0 gagal, 0 error**; `node --test sfa_mobile/tests/test_canvass_session_ui.js` 4 test lulus.
- Data site dev: `Company.default_expense_account` diperbaiki dari akun Income ke akun Expense `5110.001 - Biaya BBM - PP` agar validasi akun Expense Claim Type memakai akun bertipe Expense.
