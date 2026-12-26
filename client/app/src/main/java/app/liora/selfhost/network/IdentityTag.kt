package app.liora.selfhost.network

/** 请求绑定的本地身份修订号；只供 OkHttp 拦截器校验，不进入 HTTP 正文或 Query。 */
data class IdentityTag(val epoch: Long) {
    override fun toString(): String = "IdentityTag(epoch=$epoch)"
}

/** 保存服务器地址前的匿名连通性探测：强制指向目标根地址且不携带当前账号令牌。 */
data class ServerProbeTag(val targetRoot: String) {
    override fun toString(): String = "ServerProbeTag(targetRoot=$targetRoot)"
}
class LoginTarget(val epoch: Long, val root: String)
