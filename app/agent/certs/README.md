# Russian Trusted CA (Минцифры) for the GigaChat API

- `russian_trusted_root_ca.pem`: Russian Trusted Root CA, downloaded 2026-11-26 from
  https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt (official Госуслуги source).
  SHA-256 fingerprint D2:6D:2D:02:31:B7:C3:9F:92:CC:73:85:12:BA:54:10:35:19:E4:40:5D:68:B5:BD:70:3E:97:88:CA:8E:CF:31, valid to 2032-02-27.
- `russian_trusted_sub_ca.pem`: Russian Trusted Sub CA, from
  https://gu-st.ru/content/lending/russian_trusted_sub_ca_pem.crt, valid to 2027-03-06. Not needed by default:
  gigachat.devices.sberbank.ru and ngw.devices.sberbank.ru:9443 send the Sub CA in their chain.

`app/agent/llm_gigachat.py` verifies TLS with the root file (override with `GIGACHAT_CA_FILE`).
`GIGACHAT_VERIFY_SSL=0` turns the check off; the default is on.
