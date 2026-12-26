buildscript {
    repositories { google(); mavenCentral() }
    dependencies { classpath("com.squareup:javapoet:1.13.0") }
}
plugins {
    id("com.android.application") version "8.5.2" apply false
    id("org.jetbrains.kotlin.android") version "2.0.20" apply false
}
