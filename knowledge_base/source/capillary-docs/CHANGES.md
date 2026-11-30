# Online docs: what needs a review

Source: https://docs.capillarytech.com (branch “SDKs”). Snapshot taken 2026-11-30 06:59 UTC; 59 pages mirrored.

## Summary

- Pages changed since the last review: **1**
- Key facts failing: **1**
- New pages no guide uses: **0**
- Removed pages: **0**

## Key facts that no longer match

- **Web SDK version 1.10.6**: the text `1.10.6` is no longer on `web-sdk-getting-started`. Guides: web/direct.md, web/firebase.md.

## Changed pages

### Getting Started (`web-sdk-getting-started`)

- Page updated 2026-11-17T10:32:06.000Z → 2026-11-30T04:37:36.000Z · https://docs.capillarytech.com/docs/web-sdk-getting-started
- Guides built from it: web/direct.md, web/firebase.md
- Also check: FAQ items web-firebase-app-exists; knowledge_base/step_summaries/web.yaml; requirements for web

```diff
--- web-sdk-getting-started (reviewed)
+++ web-sdk-getting-started (current)
@@ -1,4 +1,4 @@
 ---
-updatedAt: 2026-11-17T10:32:06.000Z
+updatedAt: 2026-11-30T04:37:36.000Z
 agentTools:
   projectIndex: https://docs.capillarytech.com/llms.txt
@@ -24,5 +24,5 @@
 **Package:** `cap-hydra-web-sdk`
 
-**SDK version:** `1.10.6`
+**SDK version:** `1.10.7`
 
 **Covers:** Installation, configuration, validation, troubleshooting, and rollback — supports both direct-config bootstrap (default, no Firebase) and Remote Config bootstrap
```

## When you've updated the guides

1. Edit the guides, then the files built from them (requirements, FAQ, step texts) and run the tests and `kb lint`.
2. `python -m app.sync accept --all` (or `accept <slug>`) marks the pages as reviewed.
