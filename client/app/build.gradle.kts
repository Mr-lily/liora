import java.net.URI
import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.google.devtools.ksp")
    id("com.google.dagger.hilt.android")
    id("org.jetbrains.kotlin.plugin.serialization")
}

// 服务器地址：读取 client/local.properties 的 api.debug.base.url / api.release.base.url（该文件已 gitignore，不入库），
// Debug 缺省连接本地模拟器；Release 缺省 HTTPS 回环，可在登录页改为自建地址。
val localProps = Properties()
val localPropsFile = rootProject.file("local.properties")
if (localPropsFile.exists()) {
    localPropsFile.inputStream().use { stream -> localProps.load(stream) }
}
// Only deployment addresses are accepted here; never embed provider credentials in the app.
fun endpoint(property: String, fallback: String, tlsOnly: Boolean): String {
    val raw = localProps.getProperty(property, fallback).trim()
    val uri = URI(raw)
    require(uri.scheme in (if (tlsOnly) setOf("https") else setOf("https", "http")) &&
            !uri.host.isNullOrBlank() && uri.rawUserInfo == null && uri.rawQuery == null &&
            uri.rawFragment == null && uri.rawPath in setOf("", "/", "/api/v1", "/api/v1/"))
    return uri.toASCIIString().trimEnd('/') + "/"
}
val apiDebugRoot = endpoint("api.debug.base.url", "http://10.0.2.2:8000/", false)
val apiReleaseRoot = endpoint("api.release.base.url", "https://localhost/", true)

// 正式签名（可选）：client/keystore.properties（已 gitignore）里写
//   storeFile=../secrets/liora-release.jks
//   storePassword=...
//   keyAlias=...
//   keyPassword=...
// 没有这个文件时 release 保持未签名。注意：应用内更新要求新旧包**同一签名**，
// 从 debug 换成正式签名的那一次必须先卸载再装（系统不允许跨签名覆盖安装）。
val keystoreProps = Properties()
val keystorePropsFile = rootProject.file("keystore.properties")
if (keystorePropsFile.exists()) {
    keystorePropsFile.inputStream().use { stream -> keystoreProps.load(stream) }
}

// 版本号：默认写在下面；出包时可用 -PappVersionCode=7 -PappVersionName=0.3.4 覆盖，
// 不必每次改文件（应用内更新靠 versionCode 递增，忘了加就会「装了还是旧版」）。
val appVersionCode = (project.findProperty("appVersionCode") as String?)?.toIntOrNull() ?: 22
val appVersionName = (project.findProperty("appVersionName") as String?) ?: "0.4.7"

android {
    namespace = "app.liora.selfhost"
    compileSdk = 35

    defaultConfig {
        applicationId = "app.liora.selfhost"
        minSdk = 26
        targetSdk = 35
        versionCode = appVersionCode
        versionName = appVersionName
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    signingConfigs {
        if (keystoreProps.isNotEmpty()) {
            create("release") {
                storeFile = rootProject.file(keystoreProps.getProperty("storeFile"))
                storePassword = keystoreProps.getProperty("storePassword")
                keyAlias = keystoreProps.getProperty("keyAlias")
                keyPassword = keystoreProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        debug {
            manifestPlaceholders["allowCleartext"] = "true"
            buildConfigField("String", "API_BASE_URL", "\"$apiDebugRoot\"")
        }
        release {
            manifestPlaceholders["allowCleartext"] = "false"
            buildConfigField("String", "API_BASE_URL", "\"$apiReleaseRoot\"")
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.09.00")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.navigation:navigation-compose:2.8.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.5")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.5")
    implementation("androidx.activity:activity-compose:1.9.2")
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.datastore:datastore-preferences:1.1.1")
    implementation("androidx.hilt:hilt-navigation-compose:1.2.0")

    // 网络
    implementation("com.squareup.retrofit2:retrofit:2.11.0")
    implementation("com.squareup.retrofit2:converter-kotlinx-serialization:2.11.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")

    // Hilt 依赖注入
    implementation("com.google.dagger:hilt-android:2.52")
    ksp("com.google.dagger:hilt-compiler:2.52")

    // Media3 播放
    implementation("androidx.media3:media3-exoplayer:1.4.1")
    implementation("androidx.media3:media3-common:1.4.1")


    // 本地 JVM 单元测试
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.8.1")
}
