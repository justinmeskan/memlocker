import org.jetbrains.kotlin.gradle.dsl.JvmTarget

// The vault engine: plain Kotlin without Android, so its tests run anywhere.
plugins {
    id("org.jetbrains.kotlin.jvm")
}

kotlin {
    compilerOptions {
        jvmTarget = JvmTarget.JVM_17
        allWarningsAsErrors = true
    }
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    implementation("org.bouncycastle:bcprov-jdk18on:1.87") // Argon2id only
    compileOnly("org.json:json:20261213") // part of Android itself
    testImplementation("org.json:json:20261213")
    testImplementation(kotlin("test"))
}

tasks.test {
    useJUnitPlatform()
    // See interop.sh. Listed as an input so that Gradle does not reuse an old result.
    inputs.property("interop", providers.environmentVariable("MEMLOCKER_INTEROP").orElse(""))
}
