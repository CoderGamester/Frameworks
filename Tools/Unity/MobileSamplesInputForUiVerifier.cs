#if UNITY_EDITOR
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;
using UnityEngine.UIElements;

/// <summary>Produces clean-host evidence for the Mobile Services sample's InputForUI interaction.</summary>
[InitializeOnLoad]
internal static class MobileSamplesInputForUiVerifier
{
	private const string EnabledEnvironmentVariable = "MOBILE_SAMPLES_VERIFY_INPUTFORUI";
	private const string OutputEnvironmentVariable = "MOBILE_SAMPLES_VERIFY_OUTPUT";
	private const string StartedSessionKey = "GameLovers.MobileSamples.InputForUI.Started";
	private const string CompletedSessionKey = "GameLovers.MobileSamples.InputForUI.Completed";
	private const string StartTimeSessionKey = "GameLovers.MobileSamples.InputForUI.StartTime";
	private const string CurrentButtonClass = "sample-navigation-button--current";
	private const string ExpectedProvider = "UnityEngine.InputSystem.Plugins.InputForUI.InputSystemProvider";
	private const int OverviewPage = 0;
	private const int HapticsPage = 1;
	private const double TimeoutSeconds = 120d;

	private static bool _readyWritten;
	private static bool _screenshotRequested;
	private static bool _pointerDown;
	private static bool _pointerUp;
	private static int _screenshotFrame;
	private static Button _observedButton;
	private static string _sceneBeforeInput;
	private static string _providerBeforeInput;
	private static int _eventSystemsBeforeInput;

	private static string OutputDirectory => Environment.GetEnvironmentVariable(OutputEnvironmentVariable) ?? string.Empty;
	private static string ReadyPath => Path.Combine(OutputDirectory, "ready.txt");
	private static string ReportPath => Path.Combine(OutputDirectory, "behavior-report.txt");
	private static string ScreenshotPath => Path.Combine(OutputDirectory, "haptics.png");

	static MobileSamplesInputForUiVerifier()
	{
		if (Environment.GetEnvironmentVariable(EnabledEnvironmentVariable) != "1" ||
		    SessionState.GetBool(CompletedSessionKey, false))
		{
			return;
		}

		if (string.IsNullOrEmpty(OutputDirectory))
		{
			Debug.LogError($"Set {OutputEnvironmentVariable} to a fresh evidence directory.");
			return;
		}

		Directory.CreateDirectory(OutputDirectory);
		if (File.Exists(ReadyPath) || File.Exists(ReportPath) || File.Exists(ScreenshotPath))
		{
			Debug.LogError($"The sample verification directory already contains evidence: {OutputDirectory}");
			return;
		}

		if (string.IsNullOrEmpty(SessionState.GetString(StartTimeSessionKey, string.Empty)))
		{
			SessionState.SetString(StartTimeSessionKey, DateTime.UtcNow.Ticks.ToString());
		}

		EditorApplication.update += Tick;
	}

	private static bool TryResolveScenePaths(out string overviewPath, out string hapticsPath)
	{
		overviewPath = null;
		hapticsPath = null;
		var guids = AssetDatabase.FindAssets("t:MobileServicesSampleBuildCatalogAsset");
		if (guids.Length != 1) return false;

		var catalog = AssetDatabase.LoadAssetAtPath<ScriptableObject>(AssetDatabase.GUIDToAssetPath(guids[0]));
		if (catalog == null) return false;

		using var serialized = new SerializedObject(catalog);
		var entries = serialized.FindProperty("_entries");
		if (entries == null || !entries.isArray || entries.arraySize != 4) return false;

		var paths = new string[entries.arraySize];
		var seenPaths = new HashSet<string>(StringComparer.Ordinal);
		for (var index = 0; index < paths.Length; index++)
		{
			var entry = entries.GetArrayElementAtIndex(index);
			var page = entry.FindPropertyRelative("_page");
			var scene = entry.FindPropertyRelative("_scene");
			if (page == null || page.intValue != index || !(scene?.objectReferenceValue is SceneAsset asset)) return false;

			var path = AssetDatabase.GetAssetPath(asset);
			if (string.IsNullOrEmpty(path) || !seenPaths.Add(path)) return false;
			paths[index] = path;
		}

		overviewPath = paths[OverviewPage];
		hapticsPath = paths[HapticsPage];
		return true;
	}

	private static void Tick()
	{
		if (EditorApplication.isCompiling || EditorApplication.isUpdating ||
		    !TryResolveScenePaths(out var overviewPath, out var hapticsPath))
		{
			FailIfTimedOut("The four distinct and ordered sample scenes could not be resolved from the imported catalog.");
			return;
		}

		if (!SessionState.GetBool(StartedSessionKey, false) && !EditorApplication.isPlayingOrWillChangePlaymode)
		{
			EditorSceneManager.OpenScene(overviewPath, OpenSceneMode.Single);
			SessionState.SetBool(StartedSessionKey, true);
			EditorApplication.EnterPlaymode();
			return;
		}

		if (!EditorApplication.isPlaying)
		{
			FailIfTimedOut("The Overview scene did not enter Play Mode.");
			return;
		}

		var activeScene = SceneManager.GetActiveScene();
		var document = UnityEngine.Object.FindObjectsByType<UIDocument>(FindObjectsSortMode.None)
			.FirstOrDefault(candidate => candidate.gameObject.scene == activeScene);
		var root = document?.rootVisualElement;
		if (root?.panel == null)
		{
			FailIfTimedOut("The active sample scene's UIDocument did not attach to its panel.");
			return;
		}

		var navigation = root.Q<VisualElement>("sample-navigation");
		var button = navigation?.Query<Button>().ToList().FirstOrDefault(candidate => candidate.text == "Haptics");
		var title = root.Q<Label>(className: "sample-title")?.text;

		if (!_readyWritten)
		{
			if (activeScene.path != overviewPath || title != "Mobile Services Overview" ||
			    button == null || !button.enabledInHierarchy || button.worldBound.width <= 0f || button.worldBound.height <= 0f)
			{
				FailIfTimedOut("The catalogued Overview scene did not show an enabled Haptics navigation button.");
				return;
			}

			_observedButton = button;
			button.RegisterCallback<PointerDownEvent>(ObservePointerDown, TrickleDown.TrickleDown);
			button.RegisterCallback<PointerUpEvent>(ObservePointerUp, TrickleDown.TrickleDown);
			_sceneBeforeInput = activeScene.path;
			_providerBeforeInput = InputProviderName();
			_eventSystemsBeforeInput = EventSystemCount();
			WriteLines(ReadyPath, new[]
			{
				"editor=" + Application.unityVersion,
				"scene=" + _sceneBeforeInput,
				"title=" + title,
				"buttons=" + navigation.Query<Button>().ToList().Count,
				"hapticsBound=" + button.worldBound,
				"inputProvider=" + _providerBeforeInput,
				"eventSystems=" + _eventSystemsBeforeInput,
				"status=READY"
			});
			_readyWritten = true;
		}

		if (activeScene.path != hapticsPath || title != "Haptics Palette" ||
		    button == null || !button.ClassListContains(CurrentButtonClass) || button.enabledInHierarchy)
		{
			FailIfTimedOut("Foreground input did not open the catalogued Haptics scene and select its Haptics navigation button.");
			return;
		}

		if (!_screenshotRequested)
		{
			ScreenCapture.CaptureScreenshot(ScreenshotPath);
			_screenshotRequested = true;
			_screenshotFrame = Time.frameCount;
			return;
		}

		var screenshot = new FileInfo(ScreenshotPath);
		if (Time.frameCount - _screenshotFrame < 5 || !screenshot.Exists || screenshot.Length == 0)
		{
			FailIfTimedOut("Unity did not write the Haptics screenshot.");
			return;
		}

		var eventSystems = EventSystemCount();
		var provider = InputProviderName();
		var passed = _pointerUp && _sceneBeforeInput != activeScene.path &&
		             _eventSystemsBeforeInput == 0 && eventSystems == 0 &&
		             _providerBeforeInput == ExpectedProvider && provider == ExpectedProvider;
		WriteLines(ReportPath, new[]
		{
			"editor=" + Application.unityVersion,
			"interaction=foreground-mouse-click-haptics-navigation",
			"sceneBeforeInput=" + _sceneBeforeInput,
			"sceneAfterInput=" + activeScene.path,
			"pointerDown=" + _pointerDown,
			"pointerUp=" + _pointerUp,
			"selectedTab=Haptics",
			"title=" + title,
			"inputProviderBefore=" + _providerBeforeInput,
			"inputProvider=" + provider,
			"eventSystemsBefore=" + _eventSystemsBeforeInput,
			"eventSystems=" + eventSystems,
			"screenshotBytes=" + screenshot.Length,
			"result=" + (passed ? "PASS" : "FAIL")
		});
		Complete();
	}

	private static void ObservePointerDown(PointerDownEvent evt)
	{
		_pointerDown = evt.button == 0 && evt.pointerType == UnityEngine.UIElements.PointerType.mouse;
	}

	private static void ObservePointerUp(PointerUpEvent evt)
	{
		_pointerUp = _pointerDown && evt.button == 0 && evt.pointerType == UnityEngine.UIElements.PointerType.mouse;
	}

	private static int EventSystemCount()
	{
		return UnityEngine.Object.FindObjectsByType<MonoBehaviour>(FindObjectsInactive.Include, FindObjectsSortMode.None)
			.Count(component => component != null && IsEventSystem(component.GetType()));
	}

	private static bool IsEventSystem(Type type)
	{
		for (var current = type; current != null; current = current.BaseType)
		{
			if (current.FullName == "UnityEngine.EventSystems.EventSystem") return true;
		}

		return false;
	}

	private static string InputProviderName()
	{
		var eventProviderType = Type.GetType("UnityEngine.InputForUI.EventProvider, UnityEngine.InputForUIModule");
		const BindingFlags flags = BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;
		// Unity 6000.0 lacks the provider property but exposes the same active instance through s_impl.
		var provider = eventProviderType?.GetProperty("provider", flags)?.GetValue(null) ??
		               eventProviderType?.GetField("s_impl", flags)?.GetValue(null);
		return provider?.GetType().FullName ?? "unknown";
	}

	private static void FailIfTimedOut(string reason)
	{
		if (!long.TryParse(SessionState.GetString(StartTimeSessionKey, string.Empty), out var ticks)) return;
		if ((DateTime.UtcNow - new DateTime(ticks, DateTimeKind.Utc)).TotalSeconds < TimeoutSeconds) return;

		WriteLines(ReportPath, new[]
		{
			"editor=" + Application.unityVersion,
			"reason=" + reason,
			"result=FAIL"
		});
		Complete();
	}

	private static void WriteLines(string path, IEnumerable<string> lines)
	{
		using var stream = new FileStream(path, FileMode.CreateNew);
		using var writer = new StreamWriter(stream);
		foreach (var line in lines) writer.WriteLine(line);
	}

	private static void Complete()
	{
		SessionState.SetBool(CompletedSessionKey, true);
		_observedButton?.UnregisterCallback<PointerDownEvent>(ObservePointerDown, TrickleDown.TrickleDown);
		_observedButton?.UnregisterCallback<PointerUpEvent>(ObservePointerUp, TrickleDown.TrickleDown);
		EditorApplication.update -= Tick;
	}
}
#endif
