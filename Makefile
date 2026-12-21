.PHONY: help demo serve test test-unit test-e2e screenshots package clean

PYTHON ?= python3
PORT ?= 8765

help:
	@echo "make demo       扫描内置演示镜像并导出到 ./回捞演示恢复结果"
	@echo "make serve      启动本地网页界面（127.0.0.1:$(PORT)）"
	@echo "make test       运行全部测试（含浏览器端到端，缺少 Playwright/Chromium 时自动跳过）"
	@echo "make test-unit  只运行引擎 / 服务 / CLI 测试"
	@echo "make test-e2e   只运行浏览器端到端测试"
	@echo "make screenshots 重新生成 assets/ 中的界面截图（需要 Playwright + Chromium）"
	@echo "make clean      清理缓存与测试产物"

demo:
	$(PYTHON) -m salvage demo

serve:
	$(PYTHON) -m salvage serve --port $(PORT)

test:
	$(PYTHON) -m unittest discover -s tests -v

test-unit:
	$(PYTHON) -m unittest tests/test_engine.py tests/test_server.py -v

test-e2e:
	$(PYTHON) -m unittest tests/test_e2e.py -v

screenshots:
	$(PYTHON) scripts/capture_screenshots.py

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info .pytest_cache .ruff_cache