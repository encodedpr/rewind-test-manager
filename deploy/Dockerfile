FROM python:3.12-slim
WORKDIR /app/src
COPY --chmod=0444 src/vmtest/__init__.py src/vmtest/admin.py src/vmtest/config.py src/vmtest/history.py src/vmtest/html_report.py src/vmtest/runners.py src/vmtest/run_index.py src/vmtest/results_server.py src/vmtest/live.py src/vmtest/worker_view.py src/vmtest/job_control.py ./vmtest/
RUN chmod 0555 vmtest && python -B -c "import vmtest.results_server"
USER nobody
ENTRYPOINT ["python","-B","-m","vmtest.results_server","--container"]
