# 第三方依赖与构建工具

本仓库不附带官方软件包、上游源码、字体/媒体、签名、SDK 或工具链二进制。下面的版本为公开候选验证用版本，**不是本项目整体的许可证**。安装时保留各发行包自带的许可、版权与 NOTICE；重新分发构建产物时自行检查所选平台、二进制轮子和传递依赖的随附条款。

|用途|组件|版本及出处|上游许可或条款|
|---|---|---|---|
|基础服务器|CPython 标准库|[Python](https://www.python.org/)，要求 3.11+|Python Software Foundation 许可及自带第三方声明|
|可选 Word|python-docx|[1.2.0](https://pypi.org/project/python-docx/1.2.0/)|MIT；见发行包 LICENSE|
|可选 Word|lxml|[6.2.1](https://pypi.org/project/lxml/6.2.1/)|BSD-3-Clause；保持发行包 LICENSE.txt、LICENSES.txt，二进制 wheel 可能含另有许可的 XML 库|
|可选 Word|typing_extensions|[4.16.0](https://pypi.org/project/typing-extensions/4.16.0/)|PSF-2.0；见发行包 LICENSE|
|Android 构建|Gradle|[8.9](https://gradle.org/releases/)|Apache-2.0 及官方发行包所附依赖声明|
|Android 构建|Android Gradle Plugin / Android 平台和构建工具|[AGP 8.5.2](https://developer.android.com/build/releases/past-releases/agp-8-5-0-release-notes)；SDK Platform 35|AGP 及其依赖按发行包声明；Android SDK 按开发者下载时的适用条款，未随仓分发|
|Android 构建/运行|Kotlin Android / Kotlin 标准库|[2.0.20](https://kotlinlang.org/)|Apache-2.0 及所附声明|
|Android 构建|JavaPoet|[1.13.0](https://github.com/square/javapoet)|Apache-2.0；仅构建路径|
|Android release 传递依赖|JetBrains Annotations|13.0（由 Kotlin 标准库引入）|Apache-2.0；随所用发行包保留声明|
|Android 单测|JUnit 4|[4.13.2](https://junit.org/junit4/)|EPL-1.0；测试传递依赖按各自声明|
|Android 构建|JDK|JDK 17；由使用者安装|因选择的发行版而异，见该 JDK 发行条款|

Python 构建环境可用 `python -m pip show python-docx lxml typing-extensions` 核对安装位置和版本；Android 可运行 `gradle :app:dependencies` 查看实际解析的传递依赖。第三方的名称用于标识组件，不意味着对本项目背书。

本示例经 Gradle 离线解析的 release 运行时依赖为 `org.jetbrains.kotlin:kotlin-stdlib:2.0.20` 和 `org.jetbrains:annotations:13.0`。公开仓库中没有 APK，不包含这些二进制制品。
