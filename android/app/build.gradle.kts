plugins {
    id("com.android.application") // compiles Kotlin by itself since version 9
}

android {
    namespace = "app.memlocker"
    compileSdk = 36

    defaultConfig {
        applicationId = "app.memlocker"
        minSdk = 30 // Android 11
        targetSdk = 36
        versionCode = 1
        versionName = "0.1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "rules.pro")
            // Good enough to install it yourself. A store release needs a private key of its own.
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    lint {
        warningsAsErrors = true
        // These depend on the day, not on the code.
        disable += setOf("GradleDependency", "NewerVersionAvailable", "AndroidGradlePluginVersion", "OldTargetApi")
    }
}

dependencies {
    implementation(project(":core"))
}
