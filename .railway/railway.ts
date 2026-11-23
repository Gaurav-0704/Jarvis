// Railway Infrastructure as Code for the core service (issue #23).
// Replaces railway.json (Config as Code, deprecated after 2026-12-01).
// Generated with `railway config migrate --variables unmanaged`, then reviewed:
//   - restart policy restored (the generator dropped it),
//   - watch patterns point at this file instead of railway.json,
//   - empty start command removed (the Dockerfile CMD runs uvicorn).
// Variables stay unmanaged: values are set in the Railway dashboard and never
// appear in this repo (CLAUDE.md rule 8). The pgvector service is not managed
// here. Staging only for now; production is deferred (docs/deploy.md).
import { defineRailway, github, project, service } from "railway/iac";

// This repository manages only its own resources in the environment.
// See https://docs.railway.com/infrastructure-as-code#multi-repo-projects
export const partial = "faithful-truth";

export default defineRailway(() => {
  const core = service("faithful-truth", {
    // checkSuites: deploy only after the GitHub CI checks pass on main.
    source: github("Gaurav-0704/Jarvis", { branch: "main", checkSuites: true }),
    build: {
      buildEnvironment: "V3",
      builder: "DOCKERFILE",
      dockerfilePath: "services/core/Dockerfile",
      watchPatterns: ["services/core/**", "packages/**", "apps/mobile/**", "infra/requirements/**", ".railway/**"],
    },
    // Migrations run before traffic switches; a failure keeps the old version.
    preDeploy: "python -m jarvis_core.migrate",
    healthcheck: "/health",
    healthcheckTimeout: 60,
    deploy: {
      restartPolicyType: "ON_FAILURE",
      restartPolicyMaxRetries: 5,
    },
    replicas: { sfo: 1 },
  });

  return project("Jarvis", {
    variables: { managed: false },
    resources: [core],
  });
});
