# Deploying Satoshi Observatory

The production service has its own Compose project and persistent data volume. Caddy reaches the dashboard on the proxy network. The container does not publish a host port.

Run the following from a checkout on the server. Set `PROXY_NETWORK` if the Caddy container uses a different Docker network.

```sh
docker compose -f ops/compose.yaml up --build -d
docker compose -f ops/compose.yaml logs --tail 40 dashboard
```

For the public preview at `https://abaa.ge/satoshi/`, include the directives from `ops/path.caddy` inside the existing site's Caddy block before its fallback handler. Validate the complete Caddy configuration before a graceful reload. Verify both endpoints.

```sh
curl -fsS https://abaa.ge/satoshi/ -o /dev/null
curl -fsS https://abaa.ge/satoshi/api/overview
```

## Serving the purchased domain

Point an A record for the purchased apex domain to the server's public IPv4 address. Publish an AAAA record only if IPv6 reaches this Caddy instance. Once DNS resolves, add the following site block, validate and gracefully reload Caddy. It will obtain the TLS certificate automatically.

```caddyfile
satoshiobservatory.com {
    encode zstd gzip
    reverse_proxy satoshi-observatory:8080
}
```

Subsequent releases use the same Compose command. The volume named `satoshi-observatory_chain-state` persists when the service is rebuilt. Back up that volume as part of server maintenance.
