FROM golang:1.25-alpine AS build
WORKDIR /src
COPY go.mod *.go root.pem ./
RUN go test ./... && CGO_ENABLED=0 go build -trimpath -o /moex .
FROM scratch AS release
COPY --from=build /moex /moex
COPY root.pem /root.pem
USER 65532:65532
ENTRYPOINT ["/moex"]
