package com.rodrix.musiccreator;

import android.net.Uri;
import android.webkit.CookieManager;

import androidx.annotation.NonNull;
import androidx.annotation.Nullable;
import androidx.media3.common.C;
import androidx.media3.common.PlaybackException;
import androidx.media3.datasource.BaseDataSource;
import androidx.media3.datasource.DataSource;
import androidx.media3.datasource.DataSpec;
import androidx.media3.datasource.HttpDataSource;

import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.MalformedURLException;
import java.net.URL;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * DataSource HTTP/HTTPS seguro para Rodrix Music Creator:
 * - Inyecta la cookie de sesión WebView EXCLUSIVAMENTE cuando el host es rodrix-music-creator.onrender.com.
 * - Deshabilita redirecciones automáticas de HttpURLConnection y resuelve cada salto manualmente (máx 5),
 *   garantizando que la cookie NUNCA se propague a dominios externos tras un HTTP 301/302/303/307/308.
 * - Soporta HTTP Range (206 Partial Content), Content-Range, 416 Range Not Satisfiable y seeking exacto.
 * - Registra el último código HTTP en RodrixPlaybackDiagnostics sin almacenar cookies ni URLs privadas.
 */
public final class CookieRedirectSafeDataSource extends BaseDataSource {

    public static final String ALLOWED_COOKIE_HOST = "rodrix-music-creator.onrender.com";
    public static final int MAX_REDIRECTS = 5;
    private static final int CONNECT_TIMEOUT_MS = 15_000;
    private static final int READ_TIMEOUT_MS = 30_000;
    private static final String DEFAULT_USER_AGENT =
            "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Mobile Safari/537.36";

    private static final Pattern CONTENT_RANGE_PATTERN =
            Pattern.compile("bytes (\\d+)-(\\d+)/(\\d+|\\*)");

    public interface CookieProvider {
        @Nullable
        String getCookie(@NonNull String url);
    }

    public static final class Factory implements DataSource.Factory {
        private final CookieProvider cookieProvider;

        public Factory() {
            this(url -> {
                try {
                    return CookieManager.getInstance().getCookie(url);
                } catch (Throwable ignored) {
                    return null;
                }
            });
        }

        public Factory(@NonNull CookieProvider cookieProvider) {
            this.cookieProvider = cookieProvider;
        }

        @NonNull
        @Override
        public DataSource createDataSource() {
            return new CookieRedirectSafeDataSource(cookieProvider);
        }
    }

    private final CookieProvider cookieProvider;
    @Nullable
    private HttpURLConnection connection;
    @Nullable
    private InputStream inputStream;
    @Nullable
    private DataSpec currentDataSpec;
    @Nullable
    private Uri currentUri;
    private boolean opened = false;
    private long bytesToRead = C.LENGTH_UNSET;
    private long bytesRead = 0L;

    public CookieRedirectSafeDataSource(@NonNull CookieProvider cookieProvider) {
        super(/* isNetwork= */ true);
        this.cookieProvider = cookieProvider;
    }

    public static boolean shouldAttachSessionCookie(@Nullable String host) {
        if (host == null) return false;
        return ALLOWED_COOKIE_HOST.equalsIgnoreCase(host.trim());
    }

    public static boolean isTrustedOriginUrl(@Nullable String url) {
        if (url == null) return false;
        String clean = url.trim().toLowerCase(Locale.ROOT);
        if (!clean.startsWith("https://")) return false;
        try {
            URL parsed = new URL(clean);
            return ALLOWED_COOKIE_HOST.equalsIgnoreCase(parsed.getHost());
        } catch (Exception e) {
            return false;
        }
    }

    @Nullable
    public static String buildRangeHeader(long position, long length) {
        if (position == 0L && length == C.LENGTH_UNSET) {
            return null;
        }
        StringBuilder sb = new StringBuilder("bytes=");
        sb.append(Math.max(0L, position)).append('-');
        if (length != C.LENGTH_UNSET && length > 0L) {
            sb.append(Math.max(0L, position) + length - 1L);
        }
        return sb.toString();
    }

    public static boolean isRedirectStatus(int statusCode) {
        return statusCode == 301 || statusCode == 302 || statusCode == 303
                || statusCode == 307 || statusCode == 308;
    }

    public static boolean isRetryableHttpStatus(int statusCode) {
        return statusCode == 408 || statusCode == 429 || (statusCode >= 500 && statusCode <= 599);
    }

    public static long parseContentRangeLength(@Nullable String contentRangeHeader) {
        if (contentRangeHeader == null) return C.LENGTH_UNSET;
        Matcher m = CONTENT_RANGE_PATTERN.matcher(contentRangeHeader.trim());
        if (!m.matches()) return C.LENGTH_UNSET;
        try {
            long start = Long.parseLong(m.group(1));
            long end = Long.parseLong(m.group(2));
            if (end >= start) {
                return (end - start) + 1L;
            }
        } catch (NumberFormatException ignored) {
        }
        return C.LENGTH_UNSET;
    }

    @NonNull
    public static URL resolveRedirectUrl(@NonNull URL currentUrl, @Nullable String location) throws MalformedURLException {
        if (location == null || location.trim().isEmpty()) {
            throw new MalformedURLException("Empty redirect Location header");
        }
        URL target = new URL(currentUrl, location.trim());
        String protocol = target.getProtocol().toLowerCase(Locale.ROOT);
        if (!"https".equals(protocol) && !"http".equals(protocol)) {
            throw new MalformedURLException("Disallowed redirect protocol: " + protocol);
        }
        return target;
    }

    @Override
    public long open(@NonNull DataSpec dataSpec) throws IOException {
        this.currentDataSpec = dataSpec;
        this.bytesRead = 0L;
        this.bytesToRead = C.LENGTH_UNSET;
        transferInitializing(dataSpec);

        URL url = new URL(dataSpec.uri.toString());
        HttpURLConnection conn = null;
        int responseCode = 0;
        String responseMessage = "";
        Map<String, List<String>> responseHeaders = Collections.emptyMap();

        for (int redirectCount = 0; redirectCount <= MAX_REDIRECTS; redirectCount++) {
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(READ_TIMEOUT_MS);
            conn.setInstanceFollowRedirects(false);
            conn.setRequestMethod("GET");
            conn.setRequestProperty("User-Agent", DEFAULT_USER_AGENT);
            conn.setRequestProperty("Accept-Encoding", "identity");

            // Adjuntar cookie de sesión SOLO si el host exacto es rodrix-music-creator.onrender.com
            if (shouldAttachSessionCookie(url.getHost())) {
                String cookie = cookieProvider.getCookie(url.toString());
                if (cookie != null && !cookie.isEmpty()) {
                    conn.setRequestProperty("Cookie", cookie);
                }
            }

            String rangeHeader = buildRangeHeader(dataSpec.position, dataSpec.length);
            if (rangeHeader != null) {
                conn.setRequestProperty("Range", rangeHeader);
            }

            try {
                conn.connect();
                responseCode = conn.getResponseCode();
                responseMessage = conn.getResponseMessage();
                responseHeaders = conn.getHeaderFields() != null ? conn.getHeaderFields() : Collections.emptyMap();
                RodrixPlaybackDiagnostics.getInstance().setLastHttpStatusCode(responseCode);
            } catch (IOException e) {
                closeConnectionQuietly(conn);
                throw new HttpDataSource.HttpDataSourceException(
                        e,
                        dataSpec,
                        PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED,
                        HttpDataSource.HttpDataSourceException.TYPE_OPEN
                );
            }

            if (isRedirectStatus(responseCode)) {
                String location = conn.getHeaderField("Location");
                closeConnectionQuietly(conn);
                if (redirectCount == MAX_REDIRECTS) {
                    throw new HttpDataSource.HttpDataSourceException(
                            "Too many redirects",
                            dataSpec,
                            PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED,
                            HttpDataSource.HttpDataSourceException.TYPE_OPEN
                    );
                }
                url = resolveRedirectUrl(url, location);
                continue;
            }
            break;
        }

        if (conn == null) {
            throw new HttpDataSource.HttpDataSourceException(
                    "Connection not established",
                    dataSpec,
                    PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED,
                    HttpDataSource.HttpDataSourceException.TYPE_OPEN
            );
        }

        if (responseCode < 200 || responseCode > 299) {
            closeConnectionQuietly(conn);
            throw new HttpDataSource.InvalidResponseCodeException(
                    responseCode,
                    responseMessage,
                    null,
                    responseHeaders,
                    dataSpec,
                    new byte[0]
            );
        }

        this.connection = conn;
        this.currentUri = Uri.parse(url.toString());

        long contentLength = C.LENGTH_UNSET;
        if (responseCode == 206) {
            contentLength = parseContentRangeLength(conn.getHeaderField("Content-Range"));
        }
        if (contentLength == C.LENGTH_UNSET) {
            long headerLen = conn.getContentLengthLong();
            if (headerLen >= 0L) {
                contentLength = headerLen;
            }
        }

        long bytesToSkip = (responseCode == 200 && dataSpec.position > 0L) ? dataSpec.position : 0L;
        if (dataSpec.length != C.LENGTH_UNSET) {
            this.bytesToRead = dataSpec.length;
        } else if (contentLength != C.LENGTH_UNSET) {
            this.bytesToRead = Math.max(0L, contentLength - bytesToSkip);
        } else {
            this.bytesToRead = C.LENGTH_UNSET;
        }

        try {
            this.inputStream = conn.getInputStream();
            if (bytesToSkip > 0L) {
                skipFully(this.inputStream, bytesToSkip);
            }
        } catch (IOException e) {
            close();
            throw new HttpDataSource.HttpDataSourceException(
                    e,
                    dataSpec,
                    PlaybackException.ERROR_CODE_IO_UNSPECIFIED,
                    HttpDataSource.HttpDataSourceException.TYPE_OPEN
            );
        }

        this.opened = true;
        transferStarted(dataSpec);
        return this.bytesToRead;
    }

    private static void skipFully(@NonNull InputStream in, long bytesToSkip) throws IOException {
        byte[] skipBuffer = new byte[4096];
        long remaining = bytesToSkip;
        while (remaining > 0L) {
            int read = in.read(skipBuffer, 0, (int) Math.min(remaining, skipBuffer.length));
            if (read == -1) {
                throw new EOFException("Reached EOF before requested Range offset");
            }
            remaining -= read;
        }
    }

    @Override
    public int read(@NonNull byte[] buffer, int offset, int length) throws IOException {
        if (length == 0) return 0;
        if (bytesToRead != C.LENGTH_UNSET) {
            long remaining = bytesToRead - bytesRead;
            if (remaining <= 0L) return C.RESULT_END_OF_INPUT;
            length = (int) Math.min(length, remaining);
        }
        if (inputStream == null) {
            return C.RESULT_END_OF_INPUT;
        }
        int read;
        try {
            read = inputStream.read(buffer, offset, length);
        } catch (IOException e) {
            throw new HttpDataSource.HttpDataSourceException(
                    e,
                    currentDataSpec != null ? currentDataSpec : new DataSpec(Uri.EMPTY),
                    PlaybackException.ERROR_CODE_IO_UNSPECIFIED,
                    HttpDataSource.HttpDataSourceException.TYPE_READ
            );
        }
        if (read == -1) {
            return C.RESULT_END_OF_INPUT;
        }
        bytesRead += read;
        bytesTransferred(read);
        return read;
    }

    @Nullable
    @Override
    public Uri getUri() {
        return currentUri;
    }

    @NonNull
    @Override
    public Map<String, List<String>> getResponseHeaders() {
        if (connection != null && connection.getHeaderFields() != null) {
            return connection.getHeaderFields();
        }
        return Collections.emptyMap();
    }

    @Override
    public void close() throws IOException {
        try {
            if (inputStream != null) {
                try {
                    inputStream.close();
                } catch (IOException ignored) {
                }
                inputStream = null;
            }
        } finally {
            closeConnectionQuietly(connection);
            connection = null;
            if (opened) {
                opened = false;
                transferEnded();
            }
        }
    }

    private static void closeConnectionQuietly(@Nullable HttpURLConnection conn) {
        if (conn != null) {
            try {
                conn.disconnect();
            } catch (Throwable ignored) {
            }
        }
    }
}
