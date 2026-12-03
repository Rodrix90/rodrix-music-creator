package com.rodrix.musiccreator;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ProgressBar;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.annotation.NonNull;
import androidx.annotation.Nullable;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;
import androidx.core.content.FileProvider;
import androidx.media3.common.MediaItem;
import androidx.media3.common.PlaybackException;
import androidx.media3.common.Player;
import androidx.media3.session.MediaController;
import androidx.media3.session.SessionCommand;
import androidx.media3.session.SessionResult;
import androidx.media3.session.SessionToken;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

import com.google.common.util.concurrent.ListenableFuture;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicLong;

public class MainActivity extends AppCompatActivity {

    public static final String APP_URL = "https://rodrix-music-creator.onrender.com";
    private WebView webView;
    private ProgressBar progressBar;
    private SwipeRefreshLayout swipeRefreshLayout;
    private ValueCallback<Uri[]> filePathCallback;

    private ListenableFuture<MediaController> controllerFuture;
    @Nullable
    private MediaController mediaController;
    private volatile boolean controllerConnectionFailed = false;
    private volatile String currentTrustedWebUrl = APP_URL;

    private final List<ControllerAction> pendingControllerActions = new CopyOnWriteArrayList<>();
    private final Handler uiHandler = new Handler(Looper.getMainLooper());
    private final AtomicLong uiPushSeq = new AtomicLong(1L);
    private boolean isActivityForeground = false;

    // Cache del Ãºltimo Bundle extendido recibido desde RodrixPlaybackService
    private volatile Bundle lastExtendedState = Bundle.EMPTY;

    private interface ControllerAction {
        void run(@NonNull MediaController controller);
    }

    public static boolean isTrustedOriginUrl(@Nullable String url) {
        return CookieRedirectSafeDataSource.isTrustedOriginUrl(url);
    }

    private final Runnable uiSyncPoller = new Runnable() {
        @Override
        public void run() {
            if (!isActivityForeground) return;
            if (mediaController != null && mediaController.isConnected()) {
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            }
            uiHandler.postDelayed(this, 600);
        }
    };

    private final Player.Listener playerSyncListener = new Player.Listener() {
        @Override
        public void onIsPlayingChanged(boolean isPlaying) {
            refreshExtendedStateFromService();
            pushNativeStateToWeb();
        }

        @Override
        public void onPlaybackStateChanged(int playbackState) {
            refreshExtendedStateFromService();
            pushNativeStateToWeb();
        }

        @Override
        public void onMediaItemTransition(@Nullable MediaItem mediaItem, int reason) {
            refreshExtendedStateFromService();
            pushNativeStateToWeb();
        }

        @Override
        public void onRepeatModeChanged(int repeatMode) {
            pushNativeStateToWeb();
        }

        @Override
        public void onShuffleModeEnabledChanged(boolean shuffleModeEnabled) {
            pushNativeStateToWeb();
        }

        @Override
        public void onPlayerError(@NonNull PlaybackException error) {
            refreshExtendedStateFromService();
            pushNativeStateToWeb();
        }
    };

    private final ActivityResultLauncher<Intent> fileChooserLauncher = registerForActivityResult(
            new ActivityResultContracts.StartActivityForResult(),
            result -> {
                if (filePathCallback == null) return;
                Uri[] results = null;
                if (result.getResultCode() == RESULT_OK && result.getData() != null) {
                    Intent data = result.getData();
                    if (data.getClipData() != null) {
                        int count = data.getClipData().getItemCount();
                        results = new Uri[count];
                        for (int i = 0; i < count; i++) {
                            results[i] = data.getClipData().getItemAt(i).getUri();
                        }
                    } else if (data.getData() != null) {
                        results = new Uri[]{data.getData()};
                    }
                }
                filePathCallback.onReceiveValue(results);
                filePathCallback = null;
            }
    );

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onCreate");
        setContentView(R.layout.activity_main);

        webView = findViewById(R.id.webView);
        progressBar = findViewById(R.id.progressBar);
        swipeRefreshLayout = findViewById(R.id.swipeRefreshLayout);

        swipeRefreshLayout.setColorSchemeColors(0xFF22C55E);
        swipeRefreshLayout.setProgressBackgroundColorSchemeColor(0xFF181824);
        swipeRefreshLayout.setOnRefreshListener(() -> {
            webView.clearCache(true);
            webView.reload();
        });

        setupWebView();
        requestRequiredRuntimePermissions();

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                if (webView.canGoBack()) {
                    webView.goBack();
                } else {
                    if (mediaController != null && (mediaController.isPlaying() || mediaController.getPlayWhenReady())) {
                        moveTaskToBack(true);
                    } else {
                        finish();
                    }
                }
            }
        });

        if (savedInstanceState == null) {
            webView.loadUrl(APP_URL);
        } else {
            webView.restoreState(savedInstanceState);
        }
    }

    private void requestRequiredRuntimePermissions() {
        List<String> needed = new ArrayList<>();
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.RECORD_AUDIO);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.POST_NOTIFICATIONS);
            }
        }
        if (!needed.isEmpty()) {
            ActivityCompat.requestPermissions(this, needed.toArray(new String[0]), 101);
        }
    }

    @Override
    protected void onStart() {
        super.onStart();
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onStart");
        connectToMediaService();
    }

    @Override
    protected void onResume() {
        super.onResume();
        isActivityForeground = true;
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onResume");
        uiHandler.removeCallbacks(uiSyncPoller);
        uiHandler.post(uiSyncPoller);
    }

    @Override
    protected void onPause() {
        isActivityForeground = false;
        uiHandler.removeCallbacks(uiSyncPoller);
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onPause");
        super.onPause();
    }

    @Override
    protected void onStop() {
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onStop_unbinding_ui_controller_only");
        // Desconectar controlador UI manteniendo vivo RodrixPlaybackService en Foreground Service
        if (mediaController != null) {
            mediaController.removeListener(playerSyncListener);
            mediaController = null;
        }
        if (controllerFuture != null) {
            MediaController.releaseFuture(controllerFuture);
            controllerFuture = null;
        }
        RodrixPlaybackDiagnostics.getInstance().setBridgeConnected(false);
        super.onStop();
    }

    @Override
    public void onTrimMemory(int level) {
        super.onTrimMemory(level);
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onTrimMemory level=" + level);
    }

    @Override
    protected void onDestroy() {
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onDestroy");
        super.onDestroy();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        RodrixPlaybackDiagnostics.getInstance().recordEvent("ACTIVITY_LIFECYCLE", "onNewIntent");
        refreshExtendedStateFromService();
        pushNativeStateToWeb();
    }

    private void ensureServiceStartedForPlayback() {
        try {
            Intent intent = new Intent(this, RodrixPlaybackService.class);
            intent.setAction(RodrixPlaybackService.ACTION_PREPARE_FOREGROUND);
            ContextCompat.startForegroundService(this, intent);
            RodrixPlaybackDiagnostics.getInstance().recordEvent("FOREGROUND_REQUEST", "startForegroundService_dispatched");
        } catch (Throwable t) {
            RodrixPlaybackDiagnostics.getInstance().recordEvent(
                    "FOREGROUND_REQUEST_ERR",
                    t.getClass().getSimpleName() + ": " + t.getMessage()
            );
        }
    }

    private void connectToMediaService() {
        if (controllerFuture != null) return;
        controllerConnectionFailed = false;
        SessionToken sessionToken = new SessionToken(this, new ComponentName(this, RodrixPlaybackService.class));
        controllerFuture = new MediaController.Builder(this, sessionToken).buildAsync();
        controllerFuture.addListener(() -> {
            try {
                MediaController controller = controllerFuture.get();
                mediaController = controller;
                controllerConnectionFailed = false;
                RodrixPlaybackDiagnostics.getInstance().setBridgeConnected(true);
                controller.addListener(playerSyncListener);
                flushPendingActions(controller);
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            } catch (Exception e) {
                controllerConnectionFailed = true;
                RodrixPlaybackDiagnostics.getInstance().setBridgeConnected(false);
                RodrixPlaybackDiagnostics.getInstance().setLastMediaError("MediaController connect failed: " + e.getClass().getSimpleName(), 0);
                pushNativeStateToWeb();
            }
        }, ContextCompat.getMainExecutor(this));
    }

    private void runWithController(@NonNull ControllerAction action) {
        runOnUiThread(() -> {
            if (mediaController != null && mediaController.isConnected()) {
                action.run(mediaController);
            } else {
                pendingControllerActions.add(action);
                connectToMediaService();
            }
        });
    }

    private void flushPendingActions(@NonNull MediaController controller) {
        if (pendingControllerActions.isEmpty()) return;
        List<ControllerAction> snapshot = new ArrayList<>(pendingControllerActions);
        pendingControllerActions.clear();
        for (ControllerAction act : snapshot) {
            try {
                act.run(controller);
            } catch (Exception e) {
                RodrixPlaybackDiagnostics.getInstance().recordEvent("BRIDGE_ACTION_ERR", e.getClass().getSimpleName());
            }
        }
    }

    private void refreshExtendedStateFromService() {
        MediaController controller = mediaController;
        if (controller == null || !controller.isConnected()) return;
        try {
            ListenableFuture<SessionResult> fut = controller.sendCustomCommand(
                    new SessionCommand(RodrixPlaybackService.ACTION_GET_EXTENDED_STATE, Bundle.EMPTY),
                    Bundle.EMPTY
            );
            fut.addListener(() -> {
                try {
                    SessionResult res = fut.get();
                    if (res != null && res.extras != null) {
                        lastExtendedState = res.extras;
                    }
                } catch (Exception ignored) {
                }
            }, ContextCompat.getMainExecutor(this));
        } catch (Exception ignored) {
        }
    }

    private JSONObject buildNativeStateJson(@Nullable MediaController controller) {
        JSONObject obj = new JSONObject();
        try {
            Bundle ext = lastExtendedState != null ? lastExtendedState : Bundle.EMPTY;
            long seq = uiPushSeq.incrementAndGet();
            obj.put("seq", seq);
            obj.put("engine", "NATIVE");
            obj.put("apkVersionName", RodrixPlaybackDiagnostics.APK_VERSION_NAME);
            obj.put("apkVersionCode", RodrixPlaybackDiagnostics.APK_VERSION_CODE);
            obj.put("controllerConnected", controller != null && controller.isConnected());
            obj.put("controllerFailed", controllerConnectionFailed);
            obj.put("foregroundActive", ext.getBoolean(RodrixPlaybackService.KEY_FOREGROUND_ACTIVE, false));
            obj.put("sleepTimerMode", ext.getString(RodrixPlaybackService.KEY_SLEEP_MODE, "off"));
            obj.put("sleepTimerRemainingSec", ext.getLong(RodrixPlaybackService.KEY_SLEEP_REMAINING_SEC, 0L));
            obj.put("sleepTimerEndsAtWallMs", ext.getLong(RodrixPlaybackService.KEY_SLEEP_ENDS_AT_WALL_MS, 0L));
            obj.put("lastErrorCode", ext.getString(RodrixPlaybackService.KEY_LAST_ERROR_CODE, ""));
            obj.put("lastErrorMessage", ext.getString(RodrixPlaybackService.KEY_LAST_ERROR_MESSAGE, ""));
            obj.put("lastHttpStatus", ext.getInt(RodrixPlaybackService.KEY_LAST_HTTP_STATUS, 0));
            obj.put("pauseReason", ext.getString(RodrixPlaybackService.KEY_PAUSE_REASON, "NONE"));
            obj.put("connectivityType", ext.getString(RodrixPlaybackService.KEY_CONNECTIVITY_TYPE, "UNKNOWN"));
            obj.put("audioSessionId", ext.getInt(RodrixPlaybackService.KEY_AUDIO_SESSION_ID, 0));
            obj.put("audioEffectState", ext.getString(RodrixPlaybackService.KEY_AUDIO_EFFECT_STATE, "WAITING_VALID_SESSION"));
            obj.put("externalEqCompat", ext.getBoolean(RodrixPlaybackService.KEY_EXTERNAL_EQ_COMPAT, true));
            obj.put("directAudioMode", ext.getBoolean(RodrixPlaybackService.KEY_DIRECT_AUDIO_MODE, false));
            obj.put("audioOffloadMode", ext.getString(RodrixPlaybackService.KEY_AUDIO_OFFLOAD_MODE, "UNKNOWN"));
            obj.put("outputRoute", ext.getString(RodrixPlaybackService.KEY_OUTPUT_ROUTE, "UNKNOWN"));
            obj.put("openBroadcasts", ext.getInt(RodrixPlaybackService.KEY_OPEN_BROADCASTS, 0));
            obj.put("closeBroadcasts", ext.getInt(RodrixPlaybackService.KEY_CLOSE_BROADCASTS, 0));
            obj.put("decodedCodec", ext.getString(RodrixPlaybackService.KEY_DECODED_CODEC, ""));
            obj.put("sampleRateHz", ext.getInt(RodrixPlaybackService.KEY_SAMPLE_RATE_HZ, 0));
            obj.put("channelCount", ext.getInt(RodrixPlaybackService.KEY_CHANNEL_COUNT, 0));
            if (controller == null || !controller.isConnected()) {
                obj.put("status", controllerConnectionFailed ? "error" : "idle");
                obj.put("trackId", JSONObject.NULL);
                obj.put("currentTimeSec", 0.0);
                obj.put("durationSec", 0.0);
                obj.put("queueIndex", -1);
                obj.put("queueIds", new JSONArray());
                obj.put("shuffle", false);
                obj.put("repeatMode", "none");
                return obj;
            }

            int pb = controller.getPlaybackState();
            String status;
            if (controller.getPlayerError() != null) {
                status = "error";
            } else if (pb == Player.STATE_BUFFERING) {
                status = "loading";
            } else if (controller.isPlaying()) {
                status = "playing";
            } else if (pb == Player.STATE_IDLE && controller.getMediaItemCount() == 0) {
                status = "idle";
            } else {
                status = "paused";
            }
            MediaItem cur = controller.getCurrentMediaItem();
            String trackId = (cur != null && cur.mediaId != null && !cur.mediaId.isEmpty()) ? cur.mediaId : null;
            long posMs = Math.max(0L, controller.getCurrentPosition());
            long durMs = controller.getDuration();
            double durSec = (durMs > 0L) ? (durMs / 1000.0) : 0.0;

            JSONArray qIds = new JSONArray();
            int count = controller.getMediaItemCount();
            for (int i = 0; i < count; i++) {
                MediaItem it = controller.getMediaItemAt(i);
                if (it != null && it.mediaId != null && !it.mediaId.isEmpty()) {
                    qIds.put(it.mediaId);
                }
            }

            obj.put("status", status);
            obj.put("trackId", trackId != null ? trackId : JSONObject.NULL);
            obj.put("currentTimeSec", posMs / 1000.0);
            obj.put("durationSec", durSec);
            obj.put("queueIndex", controller.getCurrentMediaItemIndex());
            obj.put("queueIds", qIds);
            obj.put("shuffle", controller.getShuffleModeEnabled());
            obj.put("repeatMode", RodrixPlaybackService.mapRepeatModeToWeb(controller.getRepeatMode()));
        } catch (Exception ignored) {
        }
        return obj;
    }

    private void pushNativeStateToWeb() {
        if (!isActivityForeground || webView == null) return;
        if (!isTrustedOriginUrl(currentTrustedWebUrl)) return;
        JSONObject json = buildNativeStateJson(mediaController);
        String js = "if(window.GlobalAudioController && typeof window.GlobalAudioController._onNativeState==='function'){window.GlobalAudioController._onNativeState(" + json.toString() + ");}";
        runOnUiThread(() -> {
            if (webView != null && isTrustedOriginUrl(webView.getUrl())) {
                webView.evaluateJavascript(js, null);
            }
        });
    }

    private void handleLogoutCleanup() {
        RodrixPlaybackDiagnostics.getInstance().recordEvent("SECURITY", "logout_stop_native_playback_and_clear_session_cookies");
        runWithController(controller -> {
            controller.sendCustomCommand(
                    new SessionCommand(RodrixPlaybackService.ACTION_STOP_AND_CLEAR, Bundle.EMPTY),
                    Bundle.EMPTY
            );
        });
        try {
            CookieManager cm = CookieManager.getInstance();
            cm.removeSessionCookies(null);
            cm.flush();
        } catch (Throwable ignored) {
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void setupWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setSupportZoom(false);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);

        // User-Agent estÃ¡ndar para evitar el bloqueo "disallowed_useragent" de Google OAuth
        String customUA = "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Mobile Safari/537.36";
        settings.setUserAgentString(customUA);

        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(webView, true);

        webView.addJavascriptInterface(new WebAppInterface(this), "AndroidApp");
        webView.addJavascriptInterface(new NativeMediaBridge(), "AndroidMediaBridge");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                if (url == null) return false;
                if (url.startsWith(APP_URL + "/api/logout")) {
                    handleLogoutCleanup();
                    return false;
                }
                if (url.startsWith(APP_URL) ||
                    url.contains("accounts.google.com") ||
                    url.contains("google.com/o/oauth2") ||
                    url.contains("catbox.moe") ||
                    url.contains("uguu.se")) {
                    return false; // Carga dentro de la app
                }

                // Enlaces externos (WhatsApp, mail, etc.)
                try {
                    Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    startActivity(intent);
                    return true;
                } catch (ActivityNotFoundException e) {
                    return false;
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                currentTrustedWebUrl = url != null ? url : "";
                swipeRefreshLayout.setRefreshing(false);
                progressBar.setVisibility(View.GONE);
                // Garantizar que las cookies de sesiÃ³n OAuth queden sincronizadas en disco para ExoPlayer
                try {
                    CookieManager.getInstance().flush();
                } catch (Throwable ignored) {
                }
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (newProgress < 100) {
                    progressBar.setVisibility(View.VISIBLE);
                    progressBar.setProgress(newProgress);
                } else {
                    progressBar.setVisibility(View.GONE);
                }
            }

            @Override
            public boolean onShowFileChooser(WebView webView, ValueCallback<Uri[]> filePathCallback, FileChooserParams fileChooserParams) {
                if (MainActivity.this.filePathCallback != null) {
                    MainActivity.this.filePathCallback.onReceiveValue(null);
                }
                MainActivity.this.filePathCallback = filePathCallback;

                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                String[] mimetypes = {"audio/*", "video/mp4", "video/*", "application/octet-stream"};
                intent.putExtra(Intent.EXTRA_MIME_TYPES, mimetypes);
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, false);

                try {
                    fileChooserLauncher.launch(Intent.createChooser(intent, "Selecciona tu audio o grabaciÃ³n"));
                } catch (ActivityNotFoundException e) {
                    MainActivity.this.filePathCallback = null;
                    Toast.makeText(MainActivity.this, "No se encontrÃ³ explorador de archivos.", Toast.LENGTH_SHORT).show();
                    return false;
                }
                return true;
            }

            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> request.grant(request.getResources()));
            }
        });

        // Descarga de archivos de audio directo a la carpeta Descargas de Android
        webView.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition, String mimeType, long contentLength) {
                try {
                    DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
                    request.setMimeType(mimeType != null && !mimeType.isEmpty() ? mimeType : "audio/mpeg");

                    if (isTrustedOriginUrl(url)) {
                        String cookies = CookieManager.getInstance().getCookie(url);
                        if (cookies != null && !cookies.isEmpty()) {
                            request.addRequestHeader("cookie", cookies);
                        }
                    }
                    request.addRequestHeader("User-Agent", userAgent);

                    String filename = URLUtil.guessFileName(url, contentDisposition, mimeType);
                    request.setDescription("Descargando archivo de audio...");
                    request.setTitle(filename);
                    request.allowScanningByMediaScanner();
                    request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, filename);

                    DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                    if (dm != null) {
                        dm.enqueue(request);
                        Toast.makeText(getApplicationContext(), "Descargando: " + filename, Toast.LENGTH_SHORT).show();
                    }
                } catch (Exception e) {
                    try {
                        Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                        startActivity(i);
                    } catch (Exception ignored) {}
                }
            }
        });
    }

    @Override
    protected void onSaveInstanceState(@NonNull Bundle outState) {
        super.onSaveInstanceState(outState);
        webView.saveState(outState);
    }

    private boolean verifyBridgeCallerOrigin() {
        if (isTrustedOriginUrl(currentTrustedWebUrl)) {
            return true;
        }
        RodrixPlaybackDiagnostics.getInstance().recordEvent("SECURITY", "rejected_untrusted_bridge_call");
        return false;
    }

    /**
     * Puente bidireccional seguro entre GlobalAudioController (WebView) y RodrixPlaybackService (ExoPlayer Media3).
     * Garantiza una Ãºnica fuente de audio nativa y reproducciÃ³n autÃ³noma en segundo plano.
     */
    public class NativeMediaBridge {
        @JavascriptInterface
        public boolean isAvailable() {
            return verifyBridgeCallerOrigin() && !controllerConnectionFailed;
        }

        @JavascriptInterface
        public boolean isEngineReady() {
            return verifyBridgeCallerOrigin() && mediaController != null && mediaController.isConnected();
        }

        @JavascriptInterface
        public String getBridgeStatusJson() {
            JSONObject obj = new JSONObject();
            try {
                obj.put("available", isAvailable());
                obj.put("controllerConnected", mediaController != null && mediaController.isConnected());
                obj.put("controllerFailed", controllerConnectionFailed);
                obj.put("apkVersionName", RodrixPlaybackDiagnostics.APK_VERSION_NAME);
                obj.put("apkVersionCode", RodrixPlaybackDiagnostics.APK_VERSION_CODE);
                obj.put("androidSdk", Build.VERSION.SDK_INT);
            } catch (Exception ignored) {
            }
            return obj.toString();
        }

        @JavascriptInterface
        public void loadQueueAndPlay(String jsonPayload) {
            if (!verifyBridgeCallerOrigin() || jsonPayload == null || jsonPayload.isEmpty()) return;
            try {
                JSONObject root = new JSONObject(jsonPayload);
                JSONArray arr = root.optJSONArray("tracks");
                if (arr == null || arr.length() == 0) return;

                List<MediaItem> items = RodrixPlaybackService.parseMediaItems(arr);
                if (items.isEmpty()) return;

                int startIdx = Math.max(0, Math.min(items.size() - 1, root.optInt("startIndex", 0)));
                long startPosMs = Math.max(0L, root.optLong("startPositionMs", 0L));
                int repeatMode = RodrixPlaybackService.mapRepeatModeFromWeb(root.optString("repeatMode", "none"));
                boolean shuffle = root.optBoolean("shuffle", false);
                float volume = (float) Math.max(0.0, Math.min(1.0, root.optDouble("volume", 0.9)));

                // Promover explÃ­citamente el servicio a Foreground desde interacciÃ³n legÃ­tima del usuario
                runOnUiThread(MainActivity.this::ensureServiceStartedForPlayback);

                runWithController(controller -> {
                    try { CookieManager.getInstance().flush(); } catch (Throwable ignored) {}
                    controller.setMediaItems(items, startIdx, startPosMs);
                    controller.setRepeatMode(repeatMode);
                    controller.setShuffleModeEnabled(shuffle);
                    controller.setVolume(volume);
                    controller.prepare();
                    controller.play();
                    RodrixPlaybackDiagnostics.getInstance().recordEvent("BRIDGE_CMD", "loadQueueAndPlay size=" + items.size() + " startIdx=" + startIdx);
                    refreshExtendedStateFromService();
                    pushNativeStateToWeb();
                });
            } catch (Exception e) {
                RodrixPlaybackDiagnostics.getInstance().setLastMediaError("loadQueueAndPlay parse error", 0);
            }
        }

        @JavascriptInterface
        public void syncQueuePreservingCurrent(String jsonPayload) {
            if (!verifyBridgeCallerOrigin() || jsonPayload == null || jsonPayload.isEmpty()) return;
            runWithController(controller -> {
                Bundle args = new Bundle();
                args.putString(RodrixPlaybackService.EXTRA_QUEUE_JSON, jsonPayload);
                controller.sendCustomCommand(
                        new SessionCommand(RodrixPlaybackService.ACTION_REPLACE_QUEUE_KEEPING_CURRENT, Bundle.EMPTY),
                        args
                );
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void play() {
            if (!verifyBridgeCallerOrigin()) return;
            runOnUiThread(MainActivity.this::ensureServiceStartedForPlayback);
            runWithController(controller -> {
                controller.play();
                RodrixPlaybackDiagnostics.getInstance().recordEvent("BRIDGE_CMD", "play");
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void pause() {
            if (!verifyBridgeCallerOrigin()) return;
            runWithController(controller -> {
                controller.pause();
                RodrixPlaybackDiagnostics.getInstance().recordEvent("BRIDGE_CMD", "pause");
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void seekTo(long positionMs) {
            if (!verifyBridgeCallerOrigin()) return;
            runWithController(controller -> {
                controller.seekTo(Math.max(0L, positionMs));
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void playIndex(int index) {
            if (!verifyBridgeCallerOrigin()) return;
            runOnUiThread(MainActivity.this::ensureServiceStartedForPlayback);
            runWithController(controller -> {
                if (index >= 0 && index < controller.getMediaItemCount()) {
                    controller.seekTo(index, 0L);
                    controller.prepare();
                    controller.play();
                    RodrixPlaybackDiagnostics.getInstance().recordEvent("BRIDGE_CMD", "playIndex=" + index);
                    refreshExtendedStateFromService();
                    pushNativeStateToWeb();
                }
            });
        }

        @JavascriptInterface
        public void next() {
            if (!verifyBridgeCallerOrigin()) return;
            runWithController(controller -> {
                if (controller.hasNextMediaItem()) {
                    controller.seekToNextMediaItem();
                } else if (controller.getRepeatMode() == Player.REPEAT_MODE_ALL && controller.getMediaItemCount() > 0) {
                    controller.seekTo(0, 0L);
                }
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void previous() {
            if (!verifyBridgeCallerOrigin()) return;
            runWithController(controller -> {
                if (controller.getCurrentPosition() > 3000L) {
                    controller.seekTo(0L);
                } else if (controller.hasPreviousMediaItem()) {
                    controller.seekToPreviousMediaItem();
                } else if (controller.getRepeatMode() == Player.REPEAT_MODE_ALL && controller.getMediaItemCount() > 0) {
                    controller.seekTo(controller.getMediaItemCount() - 1, 0L);
                } else {
                    controller.seekTo(0L);
                }
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void setShuffle(boolean enabled) {
            if (!verifyBridgeCallerOrigin()) return;
            runWithController(controller -> {
                controller.setShuffleModeEnabled(enabled);
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void setRepeatMode(String mode) {
            if (!verifyBridgeCallerOrigin()) return;
            int mapped = RodrixPlaybackService.mapRepeatModeFromWeb(mode);
            runWithController(controller -> {
                controller.setRepeatMode(mapped);
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void setVolume(float volume) {
            if (!verifyBridgeCallerOrigin()) return;
            float clamped = Math.max(0f, Math.min(1f, volume));
            runWithController(controller -> controller.setVolume(clamped));
        }

        @JavascriptInterface
        public void setSleepTimer(String mode, long endsAtMs) {
            if (!verifyBridgeCallerOrigin()) return;
            runWithController(controller -> {
                Bundle args = new Bundle();
                args.putString(RodrixPlaybackService.EXTRA_TIMER_MODE, mode != null ? mode : "off");
                args.putLong(RodrixPlaybackService.EXTRA_TIMER_ENDS_AT_MS, endsAtMs);
                controller.sendCustomCommand(
                        new SessionCommand(RodrixPlaybackService.ACTION_SET_SLEEP_TIMER, Bundle.EMPTY),
                        args
                );
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void stopAndClear() {
            if (!verifyBridgeCallerOrigin()) return;
            runWithController(controller -> {
                controller.sendCustomCommand(
                        new SessionCommand(RodrixPlaybackService.ACTION_STOP_AND_CLEAR, Bundle.EMPTY),
                        Bundle.EMPTY
                );
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }

        @JavascriptInterface
        public void onLogout() {
            if (!verifyBridgeCallerOrigin()) return;
            runOnUiThread(MainActivity.this::handleLogoutCleanup);
        }

        @JavascriptInterface
        public String getStateJson() {
            if (!verifyBridgeCallerOrigin()) return "{}";
            return buildNativeStateJson(mediaController).toString();
        }

        @JavascriptInterface
        public void setExternalEqCompatibility(boolean enabled) {
            if (!verifyBridgeCallerOrigin()) return;
            sendAudioPrefs(enabled, null);
        }

        @JavascriptInterface
        public void setDirectAudioMode(boolean enabled) {
            if (!verifyBridgeCallerOrigin()) return;
            sendAudioPrefs(null, enabled);
        }

        @JavascriptInterface
        public String getAudioDiagnosticsJson() {
            if (!verifyBridgeCallerOrigin()) return "{}";
            return RodrixPlaybackDiagnostics.getInstance().buildDiagnosticsJson().toString();
        }

        private void sendAudioPrefs(@Nullable Boolean eq, @Nullable Boolean direct) {
            runWithController(controller -> {
                Bundle args = new Bundle();
                if (eq != null) args.putBoolean(RodrixPlaybackService.EXTRA_EXTERNAL_EQ_COMPAT, eq);
                if (direct != null) args.putBoolean(RodrixPlaybackService.EXTRA_DIRECT_AUDIO_MODE, direct);
                controller.sendCustomCommand(
                        new SessionCommand(RodrixPlaybackService.ACTION_SET_AUDIO_PREFS, Bundle.EMPTY),
                        args
                );
                refreshExtendedStateFromService();
                pushNativeStateToWeb();
            });
        }
        @JavascriptInterface
        public String getDiagnosticsReport() {
            if (!verifyBridgeCallerOrigin()) return "";
            return RodrixPlaybackDiagnostics.getInstance().buildExportableReport();
        }

        @JavascriptInterface
        public void exportDiagnosticsReport() {
            if (!verifyBridgeCallerOrigin()) return;
            new Thread(() -> {
                try {
                    String report = RodrixPlaybackDiagnostics.getInstance().buildExportableReport();
                    File diagDir = new File(getCacheDir(), "diagnostics");
                    if (!diagDir.exists()) diagDir.mkdirs();
                    File outFile = new File(diagDir, "rodrix_playback_diagnostics.txt");
                    try (FileOutputStream fos = new FileOutputStream(outFile)) {
                        fos.write(report.getBytes(StandardCharsets.UTF_8));
                        fos.flush();
                    }
                    Uri uri = FileProvider.getUriForFile(
                            MainActivity.this,
                            getPackageName() + ".fileprovider",
                            outFile
                    );
                    Intent share = new Intent(Intent.ACTION_SEND);
                    share.setType("text/plain");
                    share.putExtra(Intent.EXTRA_SUBJECT, "Rodrix Playback Diagnostics v" + RodrixPlaybackDiagnostics.APK_VERSION_NAME);
                    share.putExtra(Intent.EXTRA_STREAM, uri);
                    share.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    Intent chooser = Intent.createChooser(share, "Exportar diagnÃ³stico de reproducciÃ³n");
                    chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(chooser);
                } catch (Exception e) {
                    runOnUiThread(() -> Toast.makeText(MainActivity.this, "No se pudo exportar diagnÃ³stico.", Toast.LENGTH_SHORT).show());
                }
            }).start();
        }
    }

    public class WebAppInterface {
        Context mContext;

        WebAppInterface(Context c) {
            mContext = c;
        }

        @JavascriptInterface
        public void shareAudiosJson(String jsonUrls, String jsonTitles) {
            if (!verifyBridgeCallerOrigin()) return;
            new Thread(() -> {
                try {
                    runOnUiThread(() -> Toast.makeText(mContext, "Preparando audio(s) para WhatsApp / Telegram...", Toast.LENGTH_SHORT).show());

                    JSONArray urlsArray = new JSONArray(jsonUrls);
                    JSONArray titlesArray = new JSONArray(jsonTitles);

                    ArrayList<Uri> uriList = new ArrayList<>();
                    File cacheDir = new File(mContext.getCacheDir(), "shared_audio");
                    if (!cacheDir.exists()) cacheDir.mkdirs();

                    for (int i = 0; i < urlsArray.length(); i++) {
                        String fileUrl = urlsArray.getString(i);
                        if (!isTrustedOriginUrl(fileUrl)) continue;
                        String title = titlesArray.optString(i, "audio_" + i);
                        String cleanTitle = title.replaceAll("[\\\\/:*?\"<>|]", "_").trim();
                        if (cleanTitle.isEmpty()) cleanTitle = "audio";
                        if (!cleanTitle.toLowerCase().endsWith(".mp3")) cleanTitle += ".mp3";

                        File localFile = new File(cacheDir, cleanTitle);

                        URL url = new URL(fileUrl);
                        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                        conn.setRequestProperty("User-Agent", "Mozilla/5.0 (Linux; Android 14; Mobile)");
                        String cookies = CookieManager.getInstance().getCookie(fileUrl);
                        if (cookies != null && !cookies.isEmpty()) {
                            conn.setRequestProperty("Cookie", cookies);
                        }
                        conn.connect();

                        InputStream in = conn.getInputStream();
                        FileOutputStream out = new FileOutputStream(localFile);
                        byte[] buffer = new byte[8192];
                        int bytesRead;
                        while ((bytesRead = in.read(buffer)) != -1) {
                            out.write(buffer, 0, bytesRead);
                        }
                        out.flush();
                        out.close();
                        in.close();

                        Uri contentUri = FileProvider.getUriForFile(
                                mContext,
                                mContext.getPackageName() + ".fileprovider",
                                localFile
                        );
                        uriList.add(contentUri);
                    }

                    if (!uriList.isEmpty()) {
                        Intent shareIntent;
                        if (uriList.size() == 1) {
                            shareIntent = new Intent(Intent.ACTION_SEND);
                            shareIntent.putExtra(Intent.EXTRA_STREAM, uriList.get(0));
                        } else {
                            shareIntent = new Intent(Intent.ACTION_SEND_MULTIPLE);
                            shareIntent.putParcelableArrayListExtra(Intent.EXTRA_STREAM, uriList);
                        }
                        shareIntent.setType("audio/mpeg");
                        shareIntent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);

                        Intent chooser = Intent.createChooser(shareIntent, "Compartir con");
                        chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        mContext.startActivity(chooser);
                    }
                } catch (Exception e) {
                    runOnUiThread(() -> Toast.makeText(mContext, "Error al compartir: " + e.getMessage(), Toast.LENGTH_LONG).show());
                }
            }).start();
        }
    }
}
