package com.rodrix.musiccreator;

import androidx.media3.common.PlaybackException;
import androidx.media3.common.Player;

import org.junit.Test;

import java.net.MalformedURLException;
import java.net.URL;

import static org.junit.Assert.*;

public class PlaybackLogicTest {

    @Test
    public void sessionCookieScopedOnlyToOfficialRodrixHost() {
        assertTrue(CookieRedirectSafeDataSource.shouldAttachSessionCookie("rodrix-music-creator.onrender.com"));
        assertTrue(CookieRedirectSafeDataSource.shouldAttachSessionCookie("RODRIX-MUSIC-CREATOR.ONRENDER.COM"));
        assertFalse(CookieRedirectSafeDataSource.shouldAttachSessionCookie("evil.com"));
        assertFalse(CookieRedirectSafeDataSource.shouldAttachSessionCookie("rodrix-music-creator.onrender.com.evil.com"));
        assertFalse(CookieRedirectSafeDataSource.shouldAttachSessionCookie("catbox.moe"));
        assertFalse(CookieRedirectSafeDataSource.shouldAttachSessionCookie(null));
        assertFalse(CookieRedirectSafeDataSource.shouldAttachSessionCookie(""));
    }

    @Test
    public void trustedWebOriginEnforcedForBridge() {
        assertTrue(CookieRedirectSafeDataSource.isTrustedOriginUrl("https://rodrix-music-creator.onrender.com/"));
        assertTrue(CookieRedirectSafeDataSource.isTrustedOriginUrl("https://rodrix-music-creator.onrender.com/api/download/1/mp3"));
        assertFalse(CookieRedirectSafeDataSource.isTrustedOriginUrl("http://rodrix-music-creator.onrender.com/"));
        assertFalse(CookieRedirectSafeDataSource.isTrustedOriginUrl("https://rodrix-music-creator.onrender.com.attacker.com/"));
        assertFalse(CookieRedirectSafeDataSource.isTrustedOriginUrl("https://accounts.google.com/"));
        assertFalse(CookieRedirectSafeDataSource.isTrustedOriginUrl("javascript:alert(1)"));
        assertFalse(CookieRedirectSafeDataSource.isTrustedOriginUrl(null));
    }

    @Test
    public void rangeHeaderAndContentRangeParsing() {
        assertNull(CookieRedirectSafeDataSource.buildRangeHeader(0L, -1L));
        assertEquals("bytes=1024-", CookieRedirectSafeDataSource.buildRangeHeader(1024L, -1L));
        assertEquals("bytes=0-63", CookieRedirectSafeDataSource.buildRangeHeader(0L, 64L));
        assertEquals("bytes=100-199", CookieRedirectSafeDataSource.buildRangeHeader(100L, 100L));

        assertEquals(64L, CookieRedirectSafeDataSource.parseContentRangeLength("bytes 0-63/2048"));
        assertEquals(500L, CookieRedirectSafeDataSource.parseContentRangeLength("bytes 500-999/*"));
        assertEquals(-1L, CookieRedirectSafeDataSource.parseContentRangeLength("invalid"));
    }

    @Test
    public void redirectResolutionRejectsUnsafeProtocols() throws Exception {
        URL base = new URL("https://rodrix-music-creator.onrender.com/api/audio_file/123");
        URL rel = CookieRedirectSafeDataSource.resolveRedirectUrl(base, "/api/audio_file/456");
        assertEquals("https://rodrix-music-creator.onrender.com/api/audio_file/456", rel.toString());
        assertTrue(CookieRedirectSafeDataSource.shouldAttachSessionCookie(rel.getHost()));

        URL ext = CookieRedirectSafeDataSource.resolveRedirectUrl(base, "https://files.catbox.moe/abc.mp3");
        assertEquals("files.catbox.moe", ext.getHost());
        assertFalse(CookieRedirectSafeDataSource.shouldAttachSessionCookie(ext.getHost()));

        try {
            CookieRedirectSafeDataSource.resolveRedirectUrl(base, "file:///etc/passwd");
            fail("Should reject file:// redirect");
        } catch (MalformedURLException expected) {
            // expected
        }
    }

    @Test
    public void transientVsFatalErrorClassification() {
        assertTrue(RodrixPlaybackService.isTransientPlaybackError(
                PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED, 0));
        assertTrue(RodrixPlaybackService.isTransientPlaybackError(
                PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS, 503));
        assertTrue(RodrixPlaybackService.isTransientPlaybackError(
                PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS, 429));

        assertFalse(RodrixPlaybackService.isTransientPlaybackError(
                PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS, 401));
        assertFalse(RodrixPlaybackService.isTransientPlaybackError(
                PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS, 403));
        assertFalse(RodrixPlaybackService.isTransientPlaybackError(
                PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS, 404));
        assertFalse(RodrixPlaybackService.isTransientPlaybackError(
                PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS, 416));
    }

    @Test
    public void artworkSanitizerBlocksSvgDataUris() {
        String fallback = "https://rodrix-music-creator.onrender.com/assets/icons/icon-512.png";
        assertEquals(fallback, RodrixPlaybackService.sanitizeArtworkUrl("data:image/svg+xml,%3Csvg%3E"));
        assertEquals(fallback, RodrixPlaybackService.sanitizeArtworkUrl("https://cdn.example.com/art.svg"));
        assertEquals(fallback, RodrixPlaybackService.sanitizeArtworkUrl(""));
        assertEquals("https://cdn.example.com/cover.jpg",
                RodrixPlaybackService.sanitizeArtworkUrl("https://cdn.example.com/cover.jpg"));
    }

    @Test
    public void repeatModeRoundTripMappingMatchesWebContract() {
        assertEquals(Player.REPEAT_MODE_OFF, RodrixPlaybackService.mapRepeatModeFromWeb("none"));
        assertEquals(Player.REPEAT_MODE_ALL, RodrixPlaybackService.mapRepeatModeFromWeb("all"));
        assertEquals(Player.REPEAT_MODE_ONE, RodrixPlaybackService.mapRepeatModeFromWeb("one"));
        assertEquals(Player.REPEAT_MODE_OFF, RodrixPlaybackService.mapRepeatModeFromWeb(null));

        assertEquals("none", RodrixPlaybackService.mapRepeatModeToWeb(Player.REPEAT_MODE_OFF));
        assertEquals("all", RodrixPlaybackService.mapRepeatModeToWeb(Player.REPEAT_MODE_ALL));
        assertEquals("one", RodrixPlaybackService.mapRepeatModeToWeb(Player.REPEAT_MODE_ONE));
    }

    @Test
    public void diagnosticsBufferBoundedAndSanitizesSecrets() {
        RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();
        diag.clearForTest();

        String dirty = "Cookie=secret123 user=rodryandy@gmail.com url=https://rodrix-music-creator.onrender.com/api/audio_file/abc?token=xyz";
        String clean = RodrixPlaybackDiagnostics.sanitizeText(dirty);
        assertFalse(clean.contains("secret123"));
        assertFalse(clean.contains("rodryandy@gmail.com"));
        assertFalse(clean.contains("https://rodrix-music-creator.onrender.com"));
        assertTrue(clean.contains("[REDACTED]"));
        assertTrue(clean.contains("[EMAIL_REDACTED]"));
        assertTrue(clean.contains("[URL_REDACTED]"));

        for (int i = 0; i < 240; i++) {
            diag.recordEvent("TEST_EVENT", "seq=" + i);
        }
        assertEquals(RodrixPlaybackDiagnostics.MAX_EVENTS, diag.getEventCount());

        String report = diag.buildExportableReport();
        assertTrue(report.contains("2.2.0"));
        assertTrue(report.contains("RODRIX MUSIC STUDIO"));
        assertFalse(report.contains("rodryandy@gmail.com"));
    }

    // ---- v3.2.0 / APK 2.2.0: AudioEffect session manager (Poweramp EQ compatibility) ----
    private static final class Rec implements RodrixAudioEffectSessionManager.BroadcastDispatcher {
        final java.util.List<String> log = new java.util.ArrayList<>();
        @Override
        public void dispatch(String action, int id, String pkg, int type) {
            log.add((action.contains("OPEN") ? "OPEN:" : "CLOSE:") + id);
        }
    }

    private static RodrixAudioEffectSessionManager mgr(Rec r) {
        return new RodrixAudioEffectSessionManager("com.rodrix.musiccreator", r);
    }

    @Test
    public void audioEffectValidSessionOpensOnce() {
        Rec r = new Rec();
        RodrixAudioEffectSessionManager m = mgr(r);
        m.onAudioSessionIdChanged(42);
        m.onAudioSessionIdChanged(42);
        m.ensureSessionOpenedForPlayback(42);
        assertEquals(1, r.log.size());
        assertEquals("OPEN:42", r.log.get(0));
        assertEquals("OPENED", m.getSessionStateLabel());
        assertEquals(1, m.getOpenBroadcastCount());
    }

    @Test
    public void audioEffectInvalidSessionRejected() {
        Rec r = new Rec();
        RodrixAudioEffectSessionManager m = mgr(r);
        m.onAudioSessionIdChanged(0);
        m.onAudioSessionIdChanged(-1);
        m.ensureSessionOpenedForPlayback(0);
        assertTrue(r.log.isEmpty());
        assertEquals("WAITING_VALID_SESSION", m.getSessionStateLabel());
        assertFalse(RodrixAudioEffectSessionManager.isValidAudioSessionId(0));
        assertFalse(RodrixAudioEffectSessionManager.isValidAudioSessionId(-1));
    }

    @Test
    public void audioEffectSessionChangeClosesOldBeforeOpeningNew() {
        Rec r = new Rec();
        RodrixAudioEffectSessionManager m = mgr(r);
        m.onAudioSessionIdChanged(10);
        m.onAudioSessionIdChanged(11);
        assertEquals(java.util.Arrays.asList("OPEN:10", "CLOSE:10", "OPEN:11"), r.log);
    }

    @Test
    public void audioEffectToggleOffClosesAndOnReopens() {
        Rec r = new Rec();
        RodrixAudioEffectSessionManager m = mgr(r);
        m.onAudioSessionIdChanged(7);
        m.setExternalEqCompatEnabled(false);
        assertEquals("DISABLED_BY_USER", m.getSessionStateLabel());
        m.onAudioSessionIdChanged(7);
        assertEquals(java.util.Arrays.asList("OPEN:7", "CLOSE:7"), r.log);
        m.setExternalEqCompatEnabled(true);
        assertEquals("OPEN:7", r.log.get(2));
        assertEquals(3, r.log.size());
    }

    @Test
    public void audioEffectReleaseLeavesNoOrphanSession() {
        Rec r = new Rec();
        RodrixAudioEffectSessionManager m = mgr(r);
        m.onAudioSessionIdChanged(99);
        m.onPlayerReleased();
        m.onPlayerReleased();
        assertEquals(java.util.Arrays.asList("OPEN:99", "CLOSE:99"), r.log);
        assertFalse(m.isSessionOpen());
        assertEquals(m.getOpenBroadcastCount(), m.getCloseBroadcastCount());
    }

    @Test
    public void diagnosticsJsonIsSanitizedAndHonest() {
        RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();
        diag.clearForTest();
        String report = diag.buildExportableReport();
        assertTrue(report.contains("2.2.0"));
        assertFalse(report.toLowerCase().contains("bit-perfect garantizado"));
    }

    @Test
    public void invalidSessionClosesPreviousAndClearsKnown() {
        Rec r = new Rec();
        RodrixAudioEffectSessionManager m = mgr(r);
        m.onAudioSessionIdChanged(42);
        m.onAudioSessionIdChanged(0);
        assertEquals(java.util.Arrays.asList("OPEN:42", "CLOSE:42"), r.log);
        assertEquals(0, m.getKnownSessionId());
        assertFalse(m.isSessionOpen());
    }

    @Test
    public void failedOpenDoesNotCountAndCanRetry() {
        final boolean[] fail = {true};
        RodrixAudioEffectSessionManager m = new RodrixAudioEffectSessionManager("test", (a,id,p,t) -> {
            if (fail[0]) throw new SecurityException();
        });
        m.onAudioSessionIdChanged(5);
        assertEquals(0, m.getOpenBroadcastCount());
        assertEquals("OPEN_DISPATCH_FAILED", m.getSessionStateLabel());
        fail[0] = false;
        m.ensureSessionOpenedForPlayback(5);
        assertEquals(1, m.getOpenBroadcastCount());
        assertEquals("OPENED", m.getSessionStateLabel());
    }

    @Test
    public void failedClosePreventsOpeningAnotherSessionUntilRetry() {
        final boolean[] fail = {true};
        RodrixAudioEffectSessionManager m = new RodrixAudioEffectSessionManager("test", (a,id,p,t) -> {
            if (a.contains("CLOSE") && fail[0]) throw new SecurityException();
        });
        m.onAudioSessionIdChanged(5);
        m.onAudioSessionIdChanged(6);
        assertEquals(5, m.getOpenedSessionId());
        assertEquals(0, m.getCloseBroadcastCount());
        assertEquals(1, m.getOpenBroadcastCount());
        assertEquals("CLOSE_DISPATCH_FAILED", m.getSessionStateLabel());
        fail[0] = false;
        m.onAudioSessionIdChanged(6);
        assertEquals(6, m.getOpenedSessionId());
        assertEquals(1, m.getCloseBroadcastCount());
        assertEquals(2, m.getOpenBroadcastCount());
    }

    @Test
    public void disableFailureCanRetryWithoutPreferenceChange() {
        final boolean[] fail = {true};
        RodrixAudioEffectSessionManager m = new RodrixAudioEffectSessionManager("test", (a,id,p,t) -> {
            if (a.contains("CLOSE") && fail[0]) throw new SecurityException();
        });
        m.onAudioSessionIdChanged(5);
        m.setExternalEqCompatEnabled(false);
        assertEquals("CLOSE_DISPATCH_FAILED", m.getSessionStateLabel());
        fail[0] = false;
        m.setExternalEqCompatEnabled(false);
        assertEquals("DISABLED_BY_USER", m.getSessionStateLabel());
        assertFalse(m.isSessionOpen());
    }
}
