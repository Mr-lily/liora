package dev.liora.preview

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.text.InputFilter

/** Local, permission-free rehearsal shell; intentionally no platform client or audio provider. */
class PreviewActivity : Activity() {
    private var room = 0
    private val scripts = arrayOf(mutableListOf<String>(), mutableListOf())
    private val faqs = arrayOf(mutableMapOf<String, String>(), mutableMapOf())
    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val dp = resources.displayMetrics.density
        val gap = (16 * dp).toInt()
        val body = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(gap, gap, gap, gap)
            fitsSystemWindows = true
        }
        setContentView(ScrollView(this).apply { addView(body); fitsSystemWindows = true })
        fun text(s: String, size: Float = 16f) = TextView(this).also {
            it.text = s; it.textSize = size; body.addView(it)
        }
        fun input(hintText: String) = EditText(this).also {
            it.hint = hintText; it.filters = arrayOf(InputFilter.LengthFilter(500))
            body.addView(it)
        }
        fun button(label: String, action: () -> Unit) = Button(this).also {
            it.text = label; it.isAllCaps = false; it.setOnClickListener { action() }
            body.addView(it)
        }
        text("Liora · 离线预演", 25f)
        text("只在手机内练习。本页不出声、不开播，不连接账号；关闭本次预演或系统销毁页面后不保留内容。")
        val scope = text("当前：示例房间 A")
        button("切换房间 A / B") {
            room = 1 - room
            scope.text = "当前：示例房间 " + if (room == 0) "A" else "B"
            status.text = "已切换。现在只使用当前房间的内容。"
        }
        val line = input("一段准备好的话术")
        val indices = IntArray(2)
        button("加入当前房间话术") {
            val v = line.text.toString().trim()
            status.text = when {
                v.isEmpty() -> "请先填写话术。"
                scripts[room].size >= 60 -> "本次预演最多保存 60 条话术。"
                else -> { scripts[room].add(v); line.text.clear(); "本房间已有 ${scripts[room].size} 条。"}
            }
        }
        button("模拟下一条（无声）") {
            val rows = scripts[room]
            status.text = if (rows.isEmpty()) "本房间没有话术。" else {
                val next = rows[indices[room] % rows.size]; indices[room] = (indices[room] + 1) % rows.size
                "模拟播报：$next\n播放看门狗上限：${PlaybackWatchdog.timeoutMsFor(next) / 1_000} 秒（不是播出时长）"
            }
        }
        val question = input("常见问题")
        val answer = input("已由你核实的答案")
        button("把核实的问答加入当前房间") {
            val q = question.text.toString().trim()
            val a = answer.text.toString().trim()
            status.text = if (q.isEmpty() || a.isEmpty()) "问题和答案都要填写。"
                else if (faqs[room].size >= 60 && q !in faqs[room]) "本次预演最多保存 60 条问答。"
                else { faqs[room][q] = a; "已加入本房间；不会进入循环播报。" }
        }
        button("模拟提问") {
            status.text = faqs[room][question.text.toString().trim()] ?: "当前房间没有核实过这个答案。"
        }
        status = text("等待操作").apply { gravity = Gravity.START; setPadding(0, gap, 0, gap) }
    }
}
