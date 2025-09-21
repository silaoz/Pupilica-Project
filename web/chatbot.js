// chatbot.js

document.addEventListener("DOMContentLoaded", () => {
    const chatbotContainer = document.getElementById("chatbot-container");
    const chatbotBubble = document.getElementById("chatbot-bubble");
    const messagesContainer = document.getElementById("chatbot-messages");
    const inputField = document.getElementById("chatbot-input");
    const sendBtn = document.getElementById("chatbot-send-btn");
    const closeBtn = document.getElementById("chatbot-close");

    let menuData = [];
    let menuLoaded = false;
    let chatHistory = []; // YENİ: Sohbet geçmişini saklamak için

    function escapeHtml(s = "") {
        return s
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function linkifySafe(text = "") {
        const safe = escapeHtml(text);
        // URL’leri tıklanabilir yap (XSS güvenli)
        return safe.replace(/(https?:\/\/[^\s]+)/g, (url) => {
            const u = url.replace(/&/g, "&amp;").replace(/</g, "&lt;");
            return `<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`;
        });
    }

    function scrollToBottom() {
        messagesContainer.scrollTop = messagesContainer.scrollHeight;
    }

    function addUserMessage(message) {
        const wrapper = document.createElement("div");
        wrapper.className = "message-wrapper user";
        const bubble = document.createElement("div");
        bubble.className = "message-bubble user-message";
        bubble.textContent = message;
        wrapper.appendChild(bubble);
        messagesContainer.appendChild(wrapper);
        scrollToBottom();
        // YENİ: Kullanıcı mesajını geçmişe ekle
        chatHistory.push({ role: "user", content: message });
    }

    function addBotResponse({ text = "", options = [] }) {
        const wrapper = document.createElement("div");
        wrapper.className = "message-wrapper bot";
        const avatar = document.createElement("img");
        avatar.className = "avatar";
        avatar.src = "/static/hackotan.png"; // Avatar görsel yolu
        wrapper.appendChild(avatar);

        const contentContainer = document.createElement("div");
        contentContainer.className = "bot-content-container";
        wrapper.appendChild(contentContainer);

        const bubble = document.createElement("div");
        bubble.className = "message-bubble bot-message";
        bubble.innerHTML = linkifySafe(text);
        contentContainer.appendChild(bubble);

        // Seçenek butonları (eğer varsa)
        if (options.length > 0) {
            const optionsDiv = document.createElement("div");
            optionsDiv.className = "bot-options";
            options.forEach(opt => {
                const button = document.createElement("button");
                button.textContent = opt.title;
                button.addEventListener("click", () => {
                    handleSendMessage(opt.url); // url'i mesaj olarak gönder
                });
                optionsDiv.appendChild(button);
            });
            contentContainer.appendChild(optionsDiv);
        }

        messagesContainer.appendChild(wrapper);
        scrollToBottom();
        return wrapper;
    }

    // YENİ: API'dan gelen cevap mesajına göre history'i günceller
    function updateHistoryWithApiReply(replyText) {
        // En son eklenen bot yanıtı "Yazıyor..." mesajıysa onu sil
        const lastMessage = chatHistory[chatHistory.length - 1];
        if (lastMessage && lastMessage.content === "Yazıyor...") {
            chatHistory.pop();
        }
        // Asıl yanıtı ekle
        chatHistory.push({ role: "assistant", content: replyText });
    }

    async function handleSendMessage(message = inputField.value.trim()) {
        if (message.length === 0) return;

        addUserMessage(message);
        inputField.value = "";
        inputField.disabled = true;
        sendBtn.disabled = true;

        const typingMsg = addBotResponse({ text: "Yazıyor..." });

        try {
            const res = await fetch("/api/gemini", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    message: message,
                    history: chatHistory.slice(0, -1), // Son kullanıcı mesajı hariç geçmişi gönder
                }),
            });
            const data = await (res.ok ? res.json() : Promise.reject("API"));
            typingMsg.remove();
            addBotResponse({ text: data.reply || "Üzgünüm, bir sorun oluştu." });
            updateHistoryWithApiReply(data.reply); // YENİ: Geçmişi güncelle
        } catch {
            typingMsg.remove();
            addBotResponse({
                text: "Üzgünüm, bir hata oluştu. Lütfen daha sonra deneyin.",
            });
        } finally {
            inputField.disabled = false;
            sendBtn.disabled = false;
            inputField.placeholder = "Mesaj yazın...";
            inputField.focus();
        }
    }

    chatbotBubble.addEventListener("click", async () => {
        chatbotContainer.classList.add("open");
        if (!menuLoaded) await loadMenu();
        if (messagesContainer.innerHTML.trim() === "") showInitialMessage();
        inputField.focus();
    });

    closeBtn.addEventListener("click", () =>
        chatbotContainer.classList.remove("open")
    );

    sendBtn.addEventListener("click", (e) => {
        e.preventDefault();
        handleSendMessage();
    });

    inputField.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            handleSendMessage();
        }
    });

    // Menüyü yükle
    async function loadMenu() {
        try {
            const res = await fetch("/api/gemini/menu");
            const menu = await (res.ok ? res.json() : Promise.reject("API"));
            menuData = menu;
            menuLoaded = true;
        } catch {
            menuData = [];
            menuLoaded = true;
        }
    }

    // Başlangıç mesajını göster
    function showInitialMessage() {
        addBotResponse({
            text: "Merhaba, size nasıl yardımcı olabilirim?",
            options: menuData,
        });
    }

    loadMenu(); // Sayfa yüklendiğinde menüyü önceden yükle
});