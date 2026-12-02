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
        assertTrue(report.contains("2.1.0"));
        assertTrue(report.contains("RODRIX MUSIC CREATOR 4.0"));
        assertFalse(report.contains("rodryandy@gmail.com"));
    }
}
