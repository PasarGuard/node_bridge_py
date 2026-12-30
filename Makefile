# Newer grpcio-tools write code that needs a newer protobuf than pyproject.toml asks for.
GRPC_TOOLS_VERSION ?= 1.80.0

generate_grpc_code:
	uv run --no-project --with grpcio-tools==$(GRPC_TOOLS_VERSION) --with grpclib python -m grpc_tools.protoc \
		-I. \
		--python_out=. \
		--pyi_out=. \
		--grpclib_python_out=. \
		PasarGuardNodeBridge/common/service.proto

CN ?= localhost
SAN ?= DNS:localhost,IP:127.0.0.1

generate_server_cert:
	openssl req -x509 -newkey rsa:4096 -keyout ./certs/ssl_key.pem \
	-out ./certs/ssl_cert.pem -days 36500 -nodes \
	-subj "/CN=$(CN)" \
	-addext "subjectAltName = $(SAN)"

generate_client_cert:
	openssl req -x509 -newkey rsa:4096 -keyout ./certs/ssl_client_key.pem \
 	-out ./certs/ssl_client_cert.pem -days 36500 -nodes \
	-subj "/CN=$(CN)" \
	-addext "subjectAltName = $(SAN)"

install_uv:
	curl -LsSf https://astral.sh/uv/install.sh | sh

format:
	ruff format .
