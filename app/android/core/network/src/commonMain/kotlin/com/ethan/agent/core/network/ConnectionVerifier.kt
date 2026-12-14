package com.ethan.agent.core.network

import com.ethan.agent.core.model.AuthRequest
import com.ethan.agent.core.model.ServerUrlUtils
import io.ktor.client.request.post
import io.ktor.client.request.setBody
import io.ktor.http.ContentType
import io.ktor.http.contentType
import kotlinx.coroutines.CancellationException

/** 连接验证结果（network 层不依赖上层文案；message 已按 Web 口径映射成中文）。 */
sealed interface ConnectionVerifyResult {
    data object Ok : ConnectionVerifyResult
    data class Failed(val message: String) : ConnectionVerifyResult
}

/**
 * 连接前验证候选 Server（不触碰全局单例的 baseUrl/token 缓存）。
 *
 * 用一次性 8s 超时 client 打 `POST {origin}/api/auth`，对齐 Web
 * `verifyServerConnection` 的状态码映射与中文错误文案。
 */
object ConnectionVerifier {
    suspend fun verify(rawUrl: String, token: String): ConnectionVerifyResult {
        val normalized = ServerUrlUtils.normalize(rawUrl)
            ?: return ConnectionVerifyResult.Failed("请输入有效的 Server 地址")

        val client = NetworkFactory.createVerifyHttpClient { token }
        return try {
            val response = client.post("$normalized/api/auth") {
                contentType(ContentType.Application.Json)
                setBody(AuthRequest(token))
            }
            when {
                response.status.value == 200 -> ConnectionVerifyResult.Ok
                response.status.value == 401 || response.status.value == 403 ->
                    ConnectionVerifyResult.Failed("Token 验证失败，请检查 Access Token")
                else -> ConnectionVerifyResult.Failed("连接失败（HTTP ${response.status.value}）")
            }
        } catch (e: CancellationException) {
            // 调用方在验证中途取消（关闭表单）时必须让取消传播，不能吞成「连接失败」
            throw e
        } catch (e: Exception) {
            // expectSuccess=false：4xx/5xx 已按状态码处理；到这里基本是
            // 网络层异常（超时 / DNS / 拒绝连接 / 非 HTTP 响应）。
            ConnectionVerifyResult.Failed("无法连接到目标 Server，请检查地址或网络")
        } finally {
            client.close()
        }
    }
}
