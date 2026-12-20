#!/usr/bin/env bash
# Called under the workflow's exclusive promotion lock after the smoke test.
set -euo pipefail
ref="$IMAGE:sha-$GITHUB_SHA"

# Never overwrite a commit tag, even on a rerun with newer dependencies.
if output=$(docker pull "$ref" 2>&1); then
    revision=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$ref")
    [[ "$revision" == "$GITHUB_SHA" ]] || exit 1
    docker run --rm -i --network none "$ref" python - "$GITHUB_SHA" < .github/scripts/tpb-image.py
elif [[ "$output" == *"manifest unknown"* || "$output" == *": not found"* ]]; then
    docker tag kapowarr-tpb:candidate "$ref"
    docker push "$ref"
else
    printf '%s\n' "$output" >&2
    exit 1
fi

head_sha=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/feature/tpb-integration" --jq .object.sha)
if [[ "$head_sha" != "$GITHUB_SHA" ]]; then
    echo 'Branch has moved. Leaving dev untouched.'
    exit 0
fi
docker tag "$ref" "$IMAGE:dev"
docker push "$IMAGE:dev"
echo 'promoted=true' >> "$GITHUB_OUTPUT"
