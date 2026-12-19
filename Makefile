# 코테 코치 (Windows에서는 make 대신 kote: 예) kote, kote stop)
#   make          데이터 받아오고, 백그라운드로 서버 켜고 브라우저 열기
#   make stop     AI 작업 끝나길 기다렸다 서버 끄고, 타이머 일시정지, 데이터 올리기
#   make restart  서버 다시 켜기 (코드 수정 후, 동기화 없음)
#   make sync     데이터만 동기화 (data/ 저장소, 하루 1커밋)
#   make setup REPO=<url>  data/를 내 private 저장소에 연결 (안 하면 이 컴퓨터에만 저장)
#   make status   켜져 있는지 확인
#   make log      서버 로그 보기
#   make dev      터미널에 붙여서 실행 (Ctrl+C로 종료)
#   make PORT=9000  다른 포트로 실행
#   make app      Ubuntu용 데스크톱 앱(.deb) 빌드 (Node.js 필요, desktop/)
# 실제 동작은 coach/run.py에 있다 (Linux, macOS, Windows 공통).

PORT ?= 8765

.DEFAULT_GOAL := up
.PHONY: up start stop halt restart status log open dev sync setup app

up start stop halt restart status log open dev sync:
	@python3 coach/run.py $@ $(PORT)

setup:
	@python3 coach/run.py setup $(REPO)

app:
	@cd desktop && npm ci && npm run dist
	@echo "설치: sudo apt install $(CURDIR)/desktop/dist/kote-coach_$$(node -p "require('./desktop/package.json').version")_amd64.deb"
