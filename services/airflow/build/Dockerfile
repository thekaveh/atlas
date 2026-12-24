ARG BASE_IMAGE=apache/airflow:3.4.1@sha256:027275fd9c9e4a646b4a91e1b2a0cf4cf3bf04b3c6a7f22e7894f1d04ede55f7
FROM ${BASE_IMAGE}

USER root

RUN set -eux; \
    apt-get update; \
    # The pinned Airflow base lags Debian security updates, so the final-image
    # gate sees fixable findings the pin cannot clear (CVE-2026-56408 in
    # libexpat1). Take the published updates the same way services/spark does;
    # this trades byte-for-byte base reproducibility for a patched runtime.
    DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends; \
    apt-get install -y --no-install-recommends ca-certificates curl openjdk-21-jdk-headless; \
    rm -rf /var/lib/apt/lists/*; \
    rm -f /usr/bin/docker /home/airflow/.local/bin/uv /home/airflow/.local/bin/uvx; \
    java_home="$(dirname "$(dirname "$(readlink -f "$(command -v java)")")")"; \
    mkdir -p /opt/java; \
    ln -sfn "${java_home}" /opt/java/openjdk

ENV JAVA_HOME=/opt/java/openjdk
ENV SPARK_HOME=/home/airflow/spark
ENV PATH="${JAVA_HOME}/bin:${SPARK_HOME}/bin:${PATH}"

USER airflow

# Providers needed for the cross-stack integrations declared in the spec
# §5.3. apache-spark for SparkSubmitOperator; amazon for S3Hook (works
# with MinIO via endpoint override); openai for LiteLLM integration;
# weaviate + neo4j + postgres + redis for the per-DB Connections seeded
# by airflow-init; fab for the auth backend; common-sql for the sample
# DAG's SQLExecuteQueryOperator. (LangChain runs via PythonOperator +
# langchain-openai; no apache-airflow-providers-langchain package
# exists on PyPI.)
COPY requirements.txt /tmp/airflow-providers.txt
COPY requirements-locked.txt /tmp/airflow-providers.lock
# The official base already installs Airflow core from its matching constraints.
# Upstream explicitly limits those constraints to the core install; reapplying
# them here blocks PySpark 4.1.2's pandas floor and freezes provider transitives
# below later security fixes.
#
# The same layer drops ray/jars and swaps PySpark's jackson-core and
# jackson-databind 2.21.2 for 2.21.7, so the replaced jars never ship in a lower
# Atlas layer. Ray 2.61.0 comes from the base (the Google provider needs it) and
# Airflow never starts a Ray Java worker, so its jars are dead weight; as
# base-layer files they remain only as whiteouts.
# The jackson swap is the one services/spark/build/Dockerfile explains. The same
# layer swaps PySpark's standalone guava, snappy-java and jline jars for fixed
# releases (#1948). Copies shaded inside other jars cannot be swapped this way.
ARG SPARK_JACKSON_VERSION=2.21.7
ARG SPARK_JACKSON_CORE_SHA512=a4f38908ebf7cb3da776955c398c7b55b0c056ae7265a511b4a2a37ef5a4c6fed433d611ee4f3a1071aa966cc5d16b1fcb95a0e7d672002ece9d89367a4f8f85
ARG SPARK_JACKSON_DATABIND_SHA512=3485a31a4815ef2577b91667768eebb10bea7ece6b1b7cc0fa3c06f2746c003f4f32c19c52cc30ad13813eff9941ae212caffa9353c717d00947ab80ecc76bd3
ARG SPARK_GUAVA_VERSION=33.7.2-jre
ARG SPARK_GUAVA_SHA512=bd663dc02f2293a552d82829518435b8cfcd77b7c73eeb638aef93918ef7613ad2a869003b09d1afb4446fa74308041daa7a6aea85c1bedb17db1f5f0c2c5c0b
ARG SPARK_SNAPPY_VERSION=1.1.10.9
ARG SPARK_SNAPPY_SHA512=f987b2ba02f8fd6d3fb8f7d550148fd1818ce930deaccd32b5f187449fbb7a5cba7eae6d37c7709b0b8d593d2182982fa4d4a06a3e76ff2dd0115d1558286aac
ARG SPARK_JLINE_VERSION=3.30.15
ARG SPARK_JLINE_SHA512=4cce5906ec3747b69b763bd3f7c0a6b313aace608a36ee5ca2e782c8f1bd28baece88cb4352018462b02b53c8f36f8c0d82608e399406d7b4362cbb88db3ce40
# pip 26.3 vendors certifi 2026.10.23, which excludes the distrusted emSign
# ECC Root CA - G3. The base pip still vendors it, so upgrade before first use (#1905).
RUN python -m pip install --no-cache-dir pip==26.3
RUN python -m pip install --no-cache-dir \
      -r /tmp/airflow-providers.txt -c /tmp/airflow-providers.lock \
    && python -m pip check \
    && ray_jars="$(python -c 'import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec("ray").origin).parent / "jars")')" \
    && test -d "$ray_jars" \
    && rm -rf "$ray_jars" \
    && pyspark_jars="$(python -c 'from pathlib import Path; import pyspark; print(Path(pyspark.__file__).resolve().parent / "jars")')" \
    && cd "$pyspark_jars" \
    && test -f jackson-core-2.21.2.jar \
    && test -f jackson-databind-2.21.2.jar \
    && rm -f jackson-core-2.21.2.jar jackson-databind-2.21.2.jar \
    && curl -fsSL --retry 5 -o "jackson-core-${SPARK_JACKSON_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-core/${SPARK_JACKSON_VERSION}/jackson-core-${SPARK_JACKSON_VERSION}.jar" \
    && echo "${SPARK_JACKSON_CORE_SHA512}  jackson-core-${SPARK_JACKSON_VERSION}.jar" | sha512sum -c - \
    && curl -fsSL --retry 5 -o "jackson-databind-${SPARK_JACKSON_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-databind/${SPARK_JACKSON_VERSION}/jackson-databind-${SPARK_JACKSON_VERSION}.jar" \
    && echo "${SPARK_JACKSON_DATABIND_SHA512}  jackson-databind-${SPARK_JACKSON_VERSION}.jar" | sha512sum -c - \
    && test -f guava-33.4.8-jre.jar \
    && test -f snappy-java-1.1.10.8.jar \
    && test -f jline-3.29.0-jdk8.jar \
    && rm -f guava-33.4.8-jre.jar snappy-java-1.1.10.8.jar jline-3.29.0-jdk8.jar \
    && curl -fsSL --retry 5 -o "guava-${SPARK_GUAVA_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/com/google/guava/guava/${SPARK_GUAVA_VERSION}/guava-${SPARK_GUAVA_VERSION}.jar" \
    && echo "${SPARK_GUAVA_SHA512}  guava-${SPARK_GUAVA_VERSION}.jar" | sha512sum -c - \
    && curl -fsSL --retry 5 -o "snappy-java-${SPARK_SNAPPY_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/org/xerial/snappy/snappy-java/${SPARK_SNAPPY_VERSION}/snappy-java-${SPARK_SNAPPY_VERSION}.jar" \
    && echo "${SPARK_SNAPPY_SHA512}  snappy-java-${SPARK_SNAPPY_VERSION}.jar" | sha512sum -c - \
    && curl -fsSL --retry 5 -o "jline-${SPARK_JLINE_VERSION}-jdk8.jar" \
        "https://repo.maven.apache.org/maven2/org/jline/jline/${SPARK_JLINE_VERSION}/jline-${SPARK_JLINE_VERSION}-jdk8.jar" \
    && echo "${SPARK_JLINE_SHA512}  jline-${SPARK_JLINE_VERSION}-jdk8.jar" | sha512sum -c -

# SparkSubmitOperator shells out to spark-submit. The PySpark wheel provides
# the script and Spark distribution, but the Airflow image needs a stable
# SPARK_HOME/PATH plus the same S3A/Iceberg jars as the Spark worker image so
# the submit client can resolve s3a:// app resources and client-mode smokes.
ARG HADOOP_AWS_VERSION=3.4.2
ARG AWS_SDK_BUNDLE_VERSION=2.29.52
ARG ICEBERG_VERSION=1.11.0
ARG ICEBERG_SPARK_RUNTIME_ARTIFACT=iceberg-spark-runtime-4.1_2.13
ARG ICEBERG_AWS_BUNDLE_ARTIFACT=iceberg-aws-bundle
ARG HADOOP_AWS_SHA512=c64c5f39a58b2d6b1f33ff5c14f0575b57e29401cddc599899e8b4499bbe6c76225998f6a89dfb6711779057c0a638708d190d9cd6c9fc280d38045f9fbd9cbf
ARG AWS_SDK_BUNDLE_SHA512=a909eb82364c6272cd4ff67aaff4123e4e5de9205d21c27d1f286e7748780a7b4c2b570c41d184f0600fabe482b1dc3f28d9c60ebbd4b8795666e45ecfb4802a
ARG ICEBERG_SPARK_RUNTIME_SHA512=f4620bb2d20777146a769a8a939a5bed658e1d5708b6a5155e1f6e831c0bfd29bd1f82618dc59bc0f30399ffcb03add3e66656286692dc6c2be94e4e1f4e7479
ARG ICEBERG_AWS_BUNDLE_SHA512=bb50f7dc5f36a001efecf15e4d03eff955466f06557261fbacdd7fe0d88113c82e0b9b2af96cd554cef4a1d4c2348fc950270bc3f51cf6bf1e4526f46ce336a0

COPY --chown=airflow:0 lakehouse-smoke/LakehouseSmoke.java /tmp/atlas-lakehouse-smoke/LakehouseSmoke.java

RUN set -eux; \
    pyspark_home="$(python -c 'from pathlib import Path; import pyspark; print(Path(pyspark.__file__).resolve().parent)')"; \
    ln -sfn "${pyspark_home}" "${SPARK_HOME}"; \
    jars_dir="${pyspark_home}/jars"; \
    curl -fsSL -o "${jars_dir}/hadoop-aws-${HADOOP_AWS_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/org/apache/hadoop/hadoop-aws/${HADOOP_AWS_VERSION}/hadoop-aws-${HADOOP_AWS_VERSION}.jar"; \
    echo "${HADOOP_AWS_SHA512}  ${jars_dir}/hadoop-aws-${HADOOP_AWS_VERSION}.jar" | sha512sum -c -; \
    curl -fsSL -o "${jars_dir}/bundle-${AWS_SDK_BUNDLE_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/software/amazon/awssdk/bundle/${AWS_SDK_BUNDLE_VERSION}/bundle-${AWS_SDK_BUNDLE_VERSION}.jar"; \
    echo "${AWS_SDK_BUNDLE_SHA512}  ${jars_dir}/bundle-${AWS_SDK_BUNDLE_VERSION}.jar" | sha512sum -c -; \
    curl -fsSL -o "${jars_dir}/${ICEBERG_SPARK_RUNTIME_ARTIFACT}-${ICEBERG_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/org/apache/iceberg/${ICEBERG_SPARK_RUNTIME_ARTIFACT}/${ICEBERG_VERSION}/${ICEBERG_SPARK_RUNTIME_ARTIFACT}-${ICEBERG_VERSION}.jar"; \
    echo "${ICEBERG_SPARK_RUNTIME_SHA512}  ${jars_dir}/${ICEBERG_SPARK_RUNTIME_ARTIFACT}-${ICEBERG_VERSION}.jar" | sha512sum -c -; \
    curl -fsSL -o "${jars_dir}/${ICEBERG_AWS_BUNDLE_ARTIFACT}-${ICEBERG_VERSION}.jar" \
        "https://repo.maven.apache.org/maven2/org/apache/iceberg/${ICEBERG_AWS_BUNDLE_ARTIFACT}/${ICEBERG_VERSION}/${ICEBERG_AWS_BUNDLE_ARTIFACT}-${ICEBERG_VERSION}.jar"; \
    echo "${ICEBERG_AWS_BUNDLE_SHA512}  ${jars_dir}/${ICEBERG_AWS_BUNDLE_ARTIFACT}-${ICEBERG_VERSION}.jar" | sha512sum -c -; \
    mkdir -p /opt/airflow/atlas-jars /tmp/atlas-lakehouse-smoke/classes; \
    javac -cp "${jars_dir}/*" -d /tmp/atlas-lakehouse-smoke/classes /tmp/atlas-lakehouse-smoke/LakehouseSmoke.java; \
    jar cf /opt/airflow/atlas-jars/atlas-lakehouse-smoke.jar -C /tmp/atlas-lakehouse-smoke/classes .; \
    rm -rf /tmp/atlas-lakehouse-smoke
