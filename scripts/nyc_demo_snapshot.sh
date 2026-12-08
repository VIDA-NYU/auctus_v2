#!/usr/bin/env bash
# Save or restore the NYC demo's data (OpenSearch index + MinIO profiles) as two
# tarballs, so the demo can be brought up on another machine in under a minute
# without re-ingesting (no NYU VPN, no Portkey key, no 20-minute wait).
#
#   scripts/nyc_demo_snapshot.sh export <dir>   # write <dir>/{opensearch-data,minio-data}.tar.gz
#   scripts/nyc_demo_snapshot.sh import <dir>   # load them into a fresh demo stack
#
# The tarballs are raw volume copies, which is safe because docker-compose-nyc-demo.yml
# pins the OpenSearch and MinIO image versions. Export briefly stops OpenSearch and
# MinIO so the copy is consistent. Import refuses to overwrite existing demo data.
# Set COMPOSE_PROJECT_NAME to use a project other than auctus-nyc-demo.
set -euo pipefail

cmd=${1:-}
dir=${2:-}
if [[ -z "$cmd" || -z "$dir" ]]; then
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi

repo=$(cd "$(dirname "$0")/.." && pwd)
project=${COMPOSE_PROJECT_NAME:-auctus-nyc-demo}
compose=(docker compose -p "$project" -f "$repo/docker-compose-nyc-demo.yml")
volumes=(opensearch-data minio-data)

case "$cmd" in
  export)
    mkdir -p "$dir"
    dir=$(cd "$dir" && pwd)
    "${compose[@]}" stop opensearch minio
    for v in "${volumes[@]}"; do
      echo "Saving ${project}_$v -> $dir/$v.tar.gz"
      docker run --rm -v "${project}_$v:/v:ro" -v "$dir:/out" alpine \
        tar -C /v -czf "/out/$v.tar.gz" .
    done
    "${compose[@]}" start opensearch minio
    {
      echo "created: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
      echo "compose: docker-compose-nyc-demo.yml @ $(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown)"
      echo "ids: backend/config/nyc_demo_ids.json"
    } > "$dir/SNAPSHOT.txt"
    ls -lh "$dir"
    ;;

  import)
    dir=$(cd "$dir" && pwd)
    for v in "${volumes[@]}"; do
      [[ -f "$dir/$v.tar.gz" ]] || { echo "missing $dir/$v.tar.gz" >&2; exit 1; }
    done
    # Create the containers and their (labelled) volumes without starting anything.
    "${compose[@]}" create opensearch minio
    # A fresh MinIO volume already holds an empty .minio.sys skeleton from the image;
    # anything else (or any bucket) means the volume has real data.
    for v in "${volumes[@]}"; do
      existing=$(docker run --rm -v "${project}_$v:/v" alpine sh -c \
        "find /v -mindepth 1 -maxdepth 1 ! -name .minio.sys; find /v/.minio.sys/buckets -mindepth 1 -maxdepth 1 2>/dev/null; true")
      if [[ -n "$existing" ]]; then
        echo "${project}_$v already has data; run 'docker compose -p $project -f docker-compose-nyc-demo.yml down -v' first" >&2
        exit 1
      fi
    done
    for v in "${volumes[@]}"; do
      echo "Loading $dir/$v.tar.gz -> ${project}_$v"
      docker run --rm -v "${project}_$v:/v" -v "$dir:/in:ro" alpine \
        sh -c "rm -rf /v/.minio.sys && tar -C /v -xzpf /in/$v.tar.gz"
    done
    echo "Done. Start the demo with: docker compose -f docker-compose-nyc-demo.yml up -d --build opensearch minio backend frontend"
    ;;

  *)
    echo "unknown command: $cmd (use export or import)" >&2
    exit 1
    ;;
esac
