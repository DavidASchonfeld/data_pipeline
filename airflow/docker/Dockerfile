# must match the tag in values.yaml exactly
FROM apache/airflow:3.1.8

# root needed to install python3-venv and create venv dirs under /opt (root-owned)
USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3-venv \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# /opt/dbt-venv is isolated from Airflow's Python — dbt pins SQLAlchemy < 2.0, Airflow 3.x requires >= 2.0
# baking into the image ensures the venv survives pod restarts (runtime installs disappear on restart)
# chown here so the airflow user can run pip in the next USER block without being root
RUN python3 -m venv /opt/dbt-venv \
    && chown -R airflow: /opt/dbt-venv

# drop to airflow user to run pip — avoids "Running pip as root" warning and follows least-privilege best practice
USER airflow

# dbt-core + dbt-snowflake pinned to 1.11.x — transitive deps (dbt-adapters, dbt-common) resolved by pip
RUN /opt/dbt-venv/bin/pip install --upgrade pip \
    && /opt/dbt-venv/bin/pip install \
         dbt-core==1.11.8 \
         dbt-snowflake==1.11.0 \
         openlineage-dbt

# back to root briefly to create the ml-venv dir under /opt and set up pip cache ownership
USER root

# /opt/ml-venv: isolated venv for MLflow + ML libs — avoids conflicts with Airflow's pinned deps
# setuptools pinned <75: mlflow 2.15.1 requires it at runtime; install verified via importlib.metadata
# chown here so the airflow user can run pip in the next USER block without being root
RUN python3 -m venv /opt/ml-venv \
    && chown -R airflow: /opt/ml-venv

# OpenLineage config — console transport writes events to stdout (visible in Airflow task logs)
# To use Marquez instead, replace "console" with: type: http\n  config:\n    url: http://marquez:5000
COPY --chown=airflow:root openlineage.yml /opt/openlineage.yml

# Give the airflow user write access to the pip cache created by earlier root RUN steps
RUN mkdir -p /tmp/.cache/pip && chown -R airflow: /tmp/.cache/pip

# drop to airflow user for all remaining pip installs — non-root from here on
USER airflow

# requests/chardet pinned here to match airflow_pods.sh fallback install — fast-path verify uses these baked versions
RUN /opt/ml-venv/bin/pip install --upgrade pip \
    && /opt/ml-venv/bin/pip install \
         mlflow==3.13.0 \
         scikit-learn==1.5.2 \
         pandas==2.2.2 \
         snowflake-connector-python==3.18.0 \
         "setuptools<75" \
         "requests>=2.32.0" \
         "chardet>=3.0.2,<6" \
    && /opt/ml-venv/bin/python -c "import sklearn, mlflow, snowflake.connector, pandas; import importlib.metadata; importlib.metadata.version('setuptools'); print('ml-venv imports OK')"

# GenAI packages baked in so they survive pod restarts (runtime pip installs disappear when the pod is replaced).
# torch is installed first using the CPU-only index — without this, pip on ARM Linux resolves to the full
# CUDA build (~2.5 GB of GPU libraries that are useless on an EC2 instance with no GPU), which fills the
# disk past 86% and causes kubelet to evict the scheduler pod mid-run. The CPU wheel is ~200 MB and
# is equally fast for embedding inference on a t4g.large.
RUN /opt/ml-venv/bin/pip install --no-cache-dir \
        torch --index-url https://download.pytorch.org/whl/cpu \
    && /opt/ml-venv/bin/pip install --no-cache-dir \
        "anthropic>=0.50.0" \
        openai \
        sentence-transformers \
        psycopg2-binary \
        pgvector \
        rank-bm25 \
        sqlglot \
        beautifulsoup4 \
        pydantic \
        python-dotenv \
        "numpy<2" \
        flask \
        gunicorn \
    && /opt/ml-venv/bin/python -c "import anthropic, openai, sentence_transformers, psycopg2, pgvector, sqlglot, bs4, pydantic, dotenv, flask, gunicorn; print('genai ml-venv imports OK')"

# Bake the embedding model weights (all-MiniLM-L6-v2, ~90 MB) into the image. The model RUNS locally
# either way, but its weight file is normally downloaded from HuggingFace on first use and cached on the
# container's EPHEMERAL filesystem — so every pod restart re-fetches it from HF, unauthenticated, inside
# the retrieval hot path (an outage or anonymous rate-limit there would break retrieval). HF_HOME pins a
# fixed in-image cache dir so the runtime load (genai/embedding/local_st.py uses the same "all-MiniLM-L6-v2"
# id) hits this baked copy. Must match EMBEDDING_MODEL in genai/config.py.
ENV HF_HOME=/opt/ml-venv/hf-cache
RUN /opt/ml-venv/bin/python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"
# With the weights baked in, force offline mode so huggingface_hub never contacts the Hub at runtime
# (eliminates the network call AND the 'unauthenticated requests to the HF Hub' warning).
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

# requests warns when chardet ≥6 is installed (check: chardet must be <6); also upgrade requests itself
RUN pip install "requests>=2.32.3" "chardet>=3.0.2,<6"

# runtime packages baked in so init containers don't run pip at startup (which caused 5-7 min delays and 600s timeouts)
# NOTE: do NOT add apache-airflow-providers-snowflake or snowflake-connector-python here —
# apache/airflow:3.1.8 already bundles them; downgrading them breaks the startup probe (~7 min download)
RUN pip install \
    pymysql \
    "requests>=2.32.3" \
    "apache-airflow-providers-common-compat>=1.5.0" \
    kafka-python \
    python-dotenv \
    anthropic \
    openai \
    flask \
    pytest

# agent_data (the genai rewrite) installed into ml-venv with only the extras its runners need, straight from
# pyproject.toml so there is one dependency list; pyarrow is already present there via mlflow.
COPY --chown=airflow:root agent_data_src/ /opt/agent_data_src/
# parse = BeautifulSoup for the Silver step (Python's built-in html.parser; no lxml).
RUN /opt/ml-venv/bin/pip install --no-cache-dir "/opt/agent_data_src[lake,edgar,parse]" \
    && /opt/ml-venv/bin/python -c "import agent_data.domains.edgar.run_bronze, agent_data.domains.edgar.run_silver, deltalake, obstore, pyarrow, bs4; print('agent_data ml-venv imports OK')"

# bake genai source in so offline unit tests can run inside the pod after each deploy
COPY --chown=airflow:root genai/ /opt/airflow/genai/
# pytest.ini registers the offline/live marks — without it, --strict-markers rejects them
COPY --chown=airflow:root pytest.ini /opt/airflow/pytest.ini
