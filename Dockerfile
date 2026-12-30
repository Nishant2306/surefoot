FROM python:3.13-slim AS build
WORKDIR /build
COPY requirements.lock ./
RUN python -m venv /venv && /venv/bin/pip install --no-cache-dir --require-hashes -r requirements.lock
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir hatchling==1.33.0 \
    && pip wheel --no-cache-dir --no-deps --no-build-isolation -w /wheel . \
    && /venv/bin/pip install --no-cache-dir --no-deps /wheel/*.whl

FROM python:3.13-slim
RUN useradd --system --no-create-home surefoot
COPY --from=build /venv /venv
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1
USER surefoot
EXPOSE 8080
# One image, two services. The worker's deployment replaces the last argument.
ENTRYPOINT ["uvicorn", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-server-header"]
CMD ["surefoot.web:api"]
