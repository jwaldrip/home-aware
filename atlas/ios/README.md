# Home Aware Scan (iOS)

A SwiftUI app that walks a LiDAR iPhone or iPad through a home room by room with RoomPlan and exports a `.hascan` folder and ZIP for the Atlas converter in `../python`. The format is described in `../spec/README.md`.

## What it does

- Scans several rooms on one ARSession so they share one coordinate frame. Floors keep their measured outline, including non-rectangular rooms.
- Splits an open-plan room into areas at RoomPlan's section centers and proposes open links between them. You can keep the room whole.
- Pairs doorways seen from both rooms. A doorway seen from one room only is marked for review: it leads outside or to an unscanned room, which is left out rather than guessed.
- Keeps photos with LiDAR depth and confidence while you scan, plus an optional photo pass per room that runs world tracking with scene depth on the same session. Photos that arrive without depth are counted and skipped, never exported with missing data. You can export the plan only.
- Optional light identification: you enter your Home Assistant HTTPS address, a long-lived admin token and one `light.*` entity, then confirm. The app samples the camera with the light off, asks Home Aware to pulse that one light, keeps sampling until the server confirms, and back-projects the brightened spot through LiDAR depth. The token stays in memory only; redirects are refused so it never leaves the chosen address.
- Rooms, photos and hints are tied to the ARSession run and the room attempt they came from. If tracking is lost or the app leaves the foreground, the room in progress is discarded with its photos, and later rooms are kept in a separate session that cannot be exported together with earlier ones.

## Privacy

Nothing is uploaded. Exports are written to the app's Documents/Exports folder, visible in Files, under a unique name so earlier exports are never replaced. The folder and every export are excluded from iCloud and device backups before the app reports success. They contain photos of your home: copy them to a private computer, convert there, and import only the resulting `.haatlas` into Home Assistant.

## Synthetic example

Phones without LiDAR and the simulator get the synthetic example: an invented three-capture home (an L-shaped living area and kitchen, a hallway and a chamfered bedroom) whose 22 photos and depth maps are ray-cast from the same geometry. It goes through the same review and export as a real scan, and a synthetic light identification that contacts nothing.

## Build and test

```sh
cd atlas/ios

# Core logic (geometry, projection, lighting, ledger, export, client) on the host
swift test --package-path AtlasCore

# The same tests on an iOS simulator
(cd AtlasCore && xcodebuild test -scheme AtlasCore \
  -destination 'platform=iOS Simulator,name=iPhone 18 Pro' -derivedDataPath ../build/core)

# Unsigned simulator app and unsigned device build
xcodebuild -project HomeAwareScan.xcodeproj -scheme HomeAwareScan -configuration Debug \
  -sdk iphonesimulator -destination 'generic/platform=iOS Simulator' -derivedDataPath build/app \
  CODE_SIGNING_ALLOWED=NO build
xcodebuild -project HomeAwareScan.xcodeproj -scheme HomeAwareScan -configuration Release \
  -sdk iphoneos -destination 'generic/platform=iOS' -derivedDataPath build/device \
  CODE_SIGNING_ALLOWED=NO build
```

To drive the app without touch input, launch it on a simulator with `-HomeAwareScanDemo review`, `identify` or `export`. The export flow writes `Documents/automation-status.json` with what it observed.

Set `HASCAN_FIXTURE_DIR` when running `swift test` to write the synthetic `.hascan` folder and ZIP there.

## Ship a TestFlight build

Push a tag named `scan-v<version>`, for example `scan-v0.5.0`, on a commit that is on `main`. The `Scan TestFlight` workflow archives the app, checks the bundle, signs it with Apple's cloud-managed distribution signing and uploads it. The build number is the workflow's run number. Once Apple has processed the build, internal testers can install it from TestFlight.

- A tag on a commit that is not on `main` signs the app but uploads nothing, which makes it a safe way to test a change to the workflow itself.
- Push one tag at a time. To retry, push a new tag: re-running a run keeps its build number.
- The workflow reads four secrets from the `testflight` environment, which only accepts `scan-v*` tags: an Admin App Store Connect API key (Apple requires Admin for cloud signing from a key), its key ID, the issuer ID and the team ID.
- Internal testers are App Store Connect users added to the app's internal group in TestFlight.

## Not proven here

Capture on a real LiDAR device, RoomPlan output on real rooms, whether RoomPlan's own session delivers scene depth, and light identification against a real Home Assistant have not been run. The simulator and tests cover the synthetic path, the conversion contract and the decision logic only.
