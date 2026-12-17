# 명령 서명 프록시 (tesla-http-proxy)

테슬라 차에 명령을 보내려면 앱 키로 서명해야 해요. 이 프록시가 그 일을 해요. 서버 안(127.0.0.1:4443)에서만 열고 바깥에는 열지 않아요.

## 파일
- `/usr/local/bin/tesla-http-proxy`: 테슬라 vehicle-command 저장소에서 만든 프로그램.
- `/etc/tesla-http-proxy/private-key.pem`: 앱 키(차에 등록된 가상 키). 권한 600, 주인 `teslacmd`. 절대 화면이나 로그에 보이지 않게 해요.
- `/etc/tesla-http-proxy/tls-key.pem`(600), `tls-cert.pem`(644): 프록시용 자체 서명 인증서. Teslife는 이 인증서로만 프록시를 믿어요.
- `tesla-http-proxy.service`: systemd 서비스(사용자 `teslacmd`).

## 토큰
프록시는 토큰을 갖고 있지 않아요. Teslife가 `/var/lib/teslife/tesla-cmd/token.json`(권한 600, 주인 teslife)의 액세스 토큰을 붙여 보내요. 리프레시 토큰은 한 번만 쓸 수 있으니, 이 파일은 서버 전용으로 따로 로그인해서 만든 토큰이어야 해요.

## 확인
`systemctl status tesla-http-proxy`, `ss -ltnp | grep 4443`(127.0.0.1만 보여야 해요).
- 세션 캐시: /var/lib/teslacmd/session-cache.json (서비스의 StateDirectory, 사용자 teslacmd). 홈 디렉터리가 없는 서비스 사용자라 -session-cache로 위치를 정해요.
