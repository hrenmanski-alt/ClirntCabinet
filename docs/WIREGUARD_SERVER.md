# WireGuard-сервер на VPS

Сервер поднимает туннель, к которому подключается VPN-приложение. После подключения трафик клиента выходит в интернет через VPS.

## Параметры (публичные)

| Параметр | Значение |
|---|---|
| Endpoint | `109.69.19.34:51820` (UDP) |
| Публичный ключ сервера | `9shHb28momDRkr9Y8IZFkLPQVNJ8YArCobt3JFNgHRI=` |
| Подсеть | `10.9.0.0/24`, сервер `10.9.0.1` |
| Интерфейс | `wg0` |
| Первый клиент | `10.9.0.2`, конфиг `/home/hermes/vpn-client1.conf` |

Приватные ключи хранятся только на VPS: `/etc/wireguard/wg0.conf` (.mode 600) и `~/wg-client1.key`. В репозиторий и чат они не попадают.

## Состояние

- `wireguard` / `wireguard-tools` установлены.
- `wg-quick@wg0` — `active`, `enabled` (автозапуск).
- `net.ipv4.ip_forward=1` через `/etc/sysctl.d/99-wireguard.conf`.
- NAT: `iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE` (правила PostUp/PostDown в конфиге).
- `ufw` неактивен, UDP 51820 доступен извне.
- Проверено: handshake, пинг `10.9.0.1`, выход в интернет (`ifconfig.me` вернул IP VPS).

## Добавление клиента

На VPS:

```bash
umask 077
wg genkey > ~/wg-clientN.key
PUB=$(wg pubkey < ~/wg-clientN.key)
sudo wg set wg0 peer "$PUB" allowed-ips 10.9.0.N/32
sudo wg syncconf wg0 <(sudo wg showconf wg0)
```

Затем дописать `[Peer]` в `/etc/wireguard/wg0.conf`, чтобы клиент сохранился после перезапуска, и создать клиентский конфиг:

```
[Interface]
PrivateKey = <ключ клиента>
Address = 10.9.0.N/32
DNS = 1.1.1.1

[Peer]
PublicKey = <публичный ключ сервера>
Endpoint = 109.69.19.34:51820
AllowedIPs = 0.0.0.0/0
PersistentKeepalive = 25
```

## Важно

- Проверять доступность сайта/SSH после изменений: `curl http://127.0.0.1:8000/api/health`.
- Ротация ключей: удалить пир `sudo wg set wg0 peer <pub> remove` и убрать его секцию из конфига.
- Порт UDP 51820 должен быть открыт в панели Beget, если там включат файрвол.
