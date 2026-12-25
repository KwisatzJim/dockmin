# Development and deployment

Develop in `/Volumes/myMedia/programming_projects/dockmin` on Nikki (SSH alias
`nikki`). Pi2 is for deployment only. Keep site configuration, keys and data
on Pi2. Build the web UI on Nikki and deploy only the contents of `web/dist/`
to `/opt/dockmin/web/` after approval. Package backend releases on ARM64 Linux.

On Nikki with Node 26, run `env NODE_OPTIONS=--no-experimental-webstorage npm test --prefix web`
so Vitest uses jsdom storage. Then run `npm run build --prefix web`.

# Compose lifecycle changes

Run the simulated Docker regression scripts in README.md and the Rust tests
when changing remote commands. Test both manual and scheduled update paths
through the shared deployment script. Keep restart from silently applying
configuration edits. Never test recovery by disconnecting live containers.
