# GameLovers Frameworks

Build a Unity game with modular packages for data, gameplay, UI and mobile features. Each ships with its own samples and tests. Install only what you need.

[<img src="docs/samples/ui-sets.png" width="49%" alt="UI Sets showing health and currencies together">](docs/samples/ui-sets.png) [<img src="docs/samples/mobile-services.png" width="49%" alt="Mobile Services playground showing device status and native UI controls in the Editor">](docs/samples/mobile-services.png)

## Choose a package

Choose a package and merge its **Install** example into `Packages/manifest.json`. Include any listed Git dependencies. Unity resolves registry dependencies automatically.

| Install · latest tag | What you can build |
| --- | --- |
| [GameData](https://github.com/CoderGamester/Unity-GameData#install)<br>[![GameData tag](https://img.shields.io/github/v/tag/CoderGamester/Unity-GameData?label=)](https://github.com/CoderGamester/Unity-GameData/tags) | Store typed configs, observe changes and run deterministic math.<br>Try [Reactive UI Demo (uGUI)](https://github.com/CoderGamester/Unity-GameData/tree/master/Samples~/Reactive%20UI%20Demo%20%28uGUI%29) |
| [Spreadsheet Importer](https://github.com/CoderGamester/Unity-Spreadsheet-Importer#install)<br>[![Spreadsheet Importer tag](https://img.shields.io/github/v/tag/CoderGamester/Unity-Spreadsheet-Importer?label=)](https://github.com/CoderGamester/Unity-Spreadsheet-Importer/tags) | Turn Google Sheets, Excel or CSV into ScriptableObjects and optional JSON.<br>Try [Spreadsheet Import](https://github.com/CoderGamester/Unity-Spreadsheet-Importer/tree/master/Samples~/SpreadsheetImport) · Requires GameData |
| [Services](https://github.com/CoderGamester/Unity-Services#install)<br>[![Services tag](https://img.shields.io/github/v/tag/CoderGamester/Unity-Services?label=)](https://github.com/CoderGamester/Unity-Services/tags) | Send messages, pool objects, save state and load assets.<br>Try [Services Playground](https://github.com/CoderGamester/Unity-Services/tree/master/Samples~/ServicesPlayground) · Requires GameData, UniTask |
| [Statechart](https://github.com/CoderGamester/Statechart-HFSM#install)<br>[![Statechart tag](https://img.shields.io/github/v/tag/CoderGamester/Statechart-HFSM?label=)](https://github.com/CoderGamester/Statechart-HFSM/tags) | Run nested and parallel game states and debug transitions live.<br>Try [Game Flow](https://github.com/CoderGamester/Statechart-HFSM/tree/master/Samples~/GameFlow) · Requires UniTask |
| [UI Service](https://github.com/CoderGamester/Unity-UiService#install)<br>[![UI Service tag](https://img.shields.io/github/v/tag/CoderGamester/Unity-UiService?label=)](https://github.com/CoderGamester/Unity-UiService/tags) | Group uGUI and UI Toolkit screens with presenters. **URP only.**<br>Try [UI Sets](https://github.com/CoderGamester/Unity-UiService/tree/master/Samples~/UiSets) · Requires UniTask |
| [Mobile Services](https://github.com/CoderGamester/Unity-MobileServices#install-and-configure-native-projects)<br>[![Mobile Services tag](https://img.shields.io/github/v/tag/CoderGamester/Unity-MobileServices?label=)](https://github.com/CoderGamester/Unity-MobileServices/tags) | Add notifications, haptics, deep links and cloud saves.<br>Try [Mobile Services Samples](https://github.com/CoderGamester/Unity-MobileServices/tree/master/Samples~/MobileServicesSamples) |

## Try a sample

Select an installed package in **Window → Package Manager** and open **Samples** to explore the 19 examples. For **UI Sets**, select **Both** under **Active Input Handling** or [switch the scene’s input module](https://github.com/CoderGamester/Unity-UiService#first-success-prefabregistry).

Import **Game Flow** from Statechart, open `GameFlow.unity` and enter Play mode. Open **Tools → GameLovers → Statechart Debugger**. Select **Play**, then **Jump** in the game to see **Airborne** and **Spawning** run in parallel.

[<img src="docs/samples/game-flow.png" width="50%" alt="Game Flow during a jump in the first wave">](docs/samples/game-flow.png) [<img src="docs/samples/statechart-debugger.png" width="47%" alt="Live debugger highlighting Airborne and Spawning in parallel">](docs/samples/statechart-debugger.png)

## How the packages fit together

In this example, a designer tunes enemy stats in a spreadsheet. The game reads those stats, updates the HUD and schedules a reminder when the player leaves.

```mermaid
flowchart LR
    A[Spreadsheet Importer] -->|enemy stats| B[GameData]
    B --> C[Game logic]
    D[Services] -->|messages| C
    E[Statechart] -->|game phases| C
    C -->|HUD| F[UI Service]
    C -->|reminders| G[Mobile Services]
```

<details>
<summary>Moving from an older package?</summary>

GameData includes Configs Provider and Data Extensions. Mobile Services includes Input Extensions, Native UI and Notification Service. For Google Sheet Importer, see the [Spreadsheet Importer migration guide](https://github.com/CoderGamester/Unity-Spreadsheet-Importer/blob/master/MIGRATION.md).

</details>

## Unity compatibility

| Scope | Editor version |
| --- | --- |
| Package minimum | **Unity 6000.0** |
| Frameworks host | [Exact version in ProjectVersion.txt](ProjectSettings/ProjectVersion.txt) |
| [Compatibility runner](Tools/verify-unity-compatibility.sh) targets | `6000.0.87f1` · `6000.3.31f1` · `6000.7.1f1` |

Only **UI Service** requires URP. Test results apply to the exact Editor patch and package revision tested.

## Develop in Frameworks

Clone the host to develop or test the packages together. Open the repository root in Unity.

```bash
git clone --recurse-submodules https://github.com/CoderGamester/Frameworks.git
cd Frameworks
```

See [Contributing](CONTRIBUTING.md) for setup, PR checks and Unity tests. The [MIT license](LICENSE) covers the host. Each package includes its own license.
