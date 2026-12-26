package app.liora.selfhost.ui.screen

import app.liora.selfhost.live.CollectorReconcilePolicy
import app.liora.selfhost.update.UpdatePolicy
import org.junit.Assert.*
import org.junit.Test
import retrofit2.http.POST
import retrofit2.http.Query

class SelfHostContractTest {
    private val root = "https://liora.example.invalid/"

    @Test fun previewBindsRealSelectedVoiceAndStrictPreviewFlag() {
        val m = VoicePreviewRequests::class.java.declaredMethods.single { it.name == "preview" }
        assertEquals("/api/v1/audio/synthesize", requireNotNull(m.getAnnotation(POST::class.java)).value)
        assertEquals(listOf("text", "voice_id", "preview"),
            m.parameterAnnotations.flatMap { it.toList() }.filterIsInstance<Query>().map { it.value })
    }

    @Test fun audioDownloadedOnlyFromSelfHost() {
        val path = "/static/audio/sample-1.mp3"
        assertEquals(root.trimEnd('/') + path, previewAudioUrl(root, path))
        assertEquals(root.trimEnd('/') + path, previewAudioUrl(root, "http://127.0.0.1:8000" + path))
        for (wrong in listOf("https://foreign.example.invalid" + path, "/static/client/app.apk",
                path + "?key=bad", "http://liora.example.invalid" + path, "/static/audio/%2fraw.wav")) {
            assertThrows(Exception::class.java) { previewAudioUrl(root, wrong) }
        }
    }

    @Test fun jobsNeedExplicitAuthorizedPush() {
        assertTrue(CollectorReconcilePolicy.isCollectorSource("authorized_push"))
        for (source in listOf("", "android_manual", "manual", "unrecognized")) {
            assertFalse(CollectorReconcilePolicy.isCollectorSource(source))
        }
        assertEquals("", CollectorReconcilePolicy.resolveSource(null, null, waitingForLive = true))
    }

    @Test fun mockAndUnknownNeverClaimAWorkingRealVoice() {
        assertTrue(audioModeHint("mock").contains("不能试听"))
        assertTrue(audioModeHint("configured").contains("以本次合成为准"))
        assertTrue(audioModeHint("future").contains("未报告"))
    }

    @Test fun updateOnlyAcceptsPackagesOnSelectedOrigin() {
        assertEquals(root + "static/client/app-1.apk", UpdatePolicy.ownPackageUrl("/static/client/app-1.apk", root))
        for (wrong in listOf("https://foreign.example.invalid/static/client/app.apk",
            "http://liora.example.invalid/static/client/app.apk", "/static/audio/app.apk",
            "/static/client/payload.txt", "/static/client/%2fapp.apk", "/static/client/../app.apk")) {
            assertNull(UpdatePolicy.ownPackageUrl(wrong, root))
        }
    }
}
