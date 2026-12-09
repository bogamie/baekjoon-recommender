# 코테 코치
#   make          데이터 받아오고, 백그라운드로 서버 켜고 브라우저 열기
#   make stop     AI 작업 끝나길 기다렸다 서버 끄고, 타이머 일시정지, 데이터 올리기
#   make restart  서버 다시 켜기 (코드 수정 후, 동기화 없음)
#   make sync     데이터만 동기화 (data 브랜치, 하루 1커밋)
#   make setup    새로 clone한 컴에서 data/ 연결
#   make status   켜져 있는지 확인
#   make log      서버 로그 보기
#   make dev      터미널에 붙여서 실행 (Ctrl+C로 종료)
#   make PORT=9000  다른 포트로 실행

PORT ?= 8765
URL  := http://127.0.0.1:$(PORT)
PID  := .server.pid
LOG  := .server.log

.DEFAULT_GOAL := up
.PHONY: up start stop halt restart status log open dev sync setup

up: sync start open

start:
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then \
		echo "Already running → $(URL)"; \
	else \
		nohup python3 coach/server.py $(PORT) > $(LOG) 2>&1 & echo $$! > $(PID); \
		sleep 0.7; \
		if kill -0 $$(cat $(PID)) 2>/dev/null; then echo "Server started → $(URL)"; \
		else echo "Server failed to start. Log:"; cat $(LOG); rm -f $(PID); exit 1; fi; \
	fi

stop:
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then python3 coach/sync.py wait; fi
	@$(MAKE) --no-print-directory halt
	@python3 coach/sync.py pause
	@python3 coach/sync.py push || true

halt:
	@if [ -f $(PID) ] && kill $$(cat $(PID)) 2>/dev/null; then echo "Server stopped"; \
	else echo "No server running"; fi
	@rm -f $(PID)

restart: halt start

sync:
	@python3 coach/sync.py pull || true

setup:
	@python3 coach/sync.py setup

status:
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then echo "Running → $(URL)"; \
	else echo "Not running"; fi

log:
	@tail -n 50 -f $(LOG)

open:
	@xdg-open $(URL) >/dev/null 2>&1 || echo "Open $(URL) in a browser"

dev:
	python3 coach/server.py $(PORT)
