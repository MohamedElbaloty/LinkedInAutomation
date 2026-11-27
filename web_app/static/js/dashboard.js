/**
 * LinkedIn AI Growth Studio & Live Commenter - Client Controller v3.0
 * Provides tabbed navigation, live direct commenting (manual & AI),
 * sector radar intelligence, and schedule/token management.
 */

// Global State
let activeScheduleTimes = [];
let isPublishing = false;
let currentTargetPost = null;
let currentCommentMethod = 'manual'; // 'manual' or 'ai'
let allRadarTopics = [];
let activeSectorFilter = 'all';
let userRecentPosts = [];

document.addEventListener('DOMContentLoaded', () => {
    initMainTabs();
    initScheduleChips();
    pollSystemStatus();
    pollDashboardStats();
    loadRealLinkedInPosts();
    loadSectorRadarTopics();

    // Regular polling: status every 15s, stats every 30s
    setInterval(pollSystemStatus, 15000);
    setInterval(pollDashboardStats, 30000);
});

/* ==========================================================================
   1. Tab Navigation System
   ========================================================================== */
function initMainTabs() {
    const savedTab = localStorage.getItem('activeMainTab') || 'tab-overview';
    switchMainTab(savedTab, false);
}

function switchMainTab(tabId, save = true) {
    const validTabs = ['tab-overview', 'tab-comment', 'tab-radar', 'tab-settings'];
    if (!validTabs.includes(tabId)) tabId = 'tab-overview';

    // Update buttons
    document.querySelectorAll('.main-tab-btn').forEach(btn => {
        btn.classList.remove('active');
    });
    const activeBtn = document.getElementById(`btn-${tabId}`);
    if (activeBtn) activeBtn.classList.add('active');

    // Update panes
    document.querySelectorAll('.tab-pane').forEach(pane => {
        pane.classList.remove('active');
    });
    const activePane = document.getElementById(tabId);
    if (activePane) activePane.classList.add('active');

    if (save) {
        localStorage.setItem('activeMainTab', tabId);
    }
}

/* ==========================================================================
   2. System Health & Dashboard KPIs Polling
   ========================================================================== */
async function pollDashboardStats() {
    try {
        const resp = await fetch('/api/stats');
        const data = await resp.json();

        // Update KPIs
        const totalElem = document.getElementById('kpi-total-posted');
        if (totalElem) totalElem.textContent = data.total_posted !== undefined ? data.total_posted : '--';

        const commentsElem = document.getElementById('kpi-comments-today');
        if (commentsElem) {
            commentsElem.textContent = `${data.comments_today || 0} / ${data.max_daily_comments || 4}`;
        }

        const nextSlotElem = document.getElementById('kpi-next-slot');
        if (nextSlotElem) {
            nextSlotElem.textContent = data.next_run ? data.next_run : 'مجدول';
        }
    } catch (e) {
        console.debug('Stats poll skipped:', e);
    }
}

async function pollSystemStatus() {
    if (isPublishing) return;
    try {
        const resp = await fetch('/api/status');
        const data = await resp.json();

        // Update next/last displays in settings tab
        const nextDisplay = document.getElementById('next-run-display');
        if (nextDisplay) {
            nextDisplay.textContent = data.next_run ? data.next_run : 'حسب أوقات الجدولة';
        }

        const lastDisplay = document.getElementById('last-run-display');
        if (lastDisplay && data.last_run) {
            lastDisplay.textContent = data.last_run;
        }

        // Update scheduler toggle
        const toggle = document.getElementById('scheduler-toggle');
        if (toggle && toggle.checked !== data.scheduler_enabled) {
            toggle.checked = data.scheduler_enabled;
        }

        // Update LinkedIn status badge in header
        const lkBadge = document.getElementById('linkedin-status-badge');
        const lkLabel = document.getElementById('linkedin-status-label');
        if (lkBadge && lkLabel) {
            if (data.linkedin_token_expired) {
                lkBadge.className = 'status-badge badge-danger';
                lkLabel.textContent = 'LinkedIn: التوكن منتهي — حدّثه من الإعدادات';
            } else if (data.linkedin_connected) {
                lkBadge.className = 'status-badge badge-success';
                lkLabel.textContent = 'LinkedIn API: متصل وآمن 🟢';
            } else {
                lkBadge.className = 'status-badge badge-warning';
                lkLabel.textContent = 'LinkedIn: يتطلب إدخال الـ Token ⚠️';
            }
        }

        const expiredNote = document.getElementById('linkedin-token-expired-note');
        if (expiredNote) {
            expiredNote.style.display = data.linkedin_token_expired ? 'block' : 'none';
        }
    } catch (e) {
        console.debug('Status poll skipped:', e);
    }
}

/* ==========================================================================
   3. Live LinkedIn Commenter Studio (Manual & AI)
   ========================================================================== */

function switchCommentSourceMode(mode) {
    document.querySelectorAll('.source-chip').forEach(c => c.classList.remove('active'));
    const activeChip = document.getElementById(`chip-src-${mode}`);
    if (activeChip) activeChip.classList.add('active');

    const inputRow = document.getElementById('target-input-row');
    const quickList = document.getElementById('user-posts-quick-list');

    if (mode === 'my-posts') {
        if (inputRow) inputRow.style.display = 'none';
        if (quickList) quickList.style.display = 'block';
        loadRealLinkedInPosts();
    } else if (mode === 'radar') {
        switchMainTab('tab-radar');
        showToast('اختر أي موضوع من رادار القطاعات وسيتم تحميله فوراً في محرر التعليق', 'info', 4000);
    } else {
        if (inputRow) inputRow.style.display = 'flex';
        if (quickList) quickList.style.display = 'none';
    }
}

async function pasteFromClipboard() {
    try {
        const text = await navigator.clipboard.readText();
        const input = document.getElementById('target-post-url-input');
        if (input && text) {
            input.value = text.trim();
            onTargetUrlChanged();
            showToast('تم لصق الرابط بنجاح!', 'success', 2000);
        }
    } catch (err) {
        showToast('يرجى لصق الرابط يدوياً (Ctrl+V)', 'warning', 2500);
    }
}

function onTargetUrlChanged() {
    const input = document.getElementById('target-post-url-input');
    const val = input ? input.value.trim() : '';

    if (!val) {
        hideVerifiedCard();
        currentTargetPost = null;
        return;
    }

    // Try extracting URN
    const urn = extractLinkedInUrn(val);
    const isLinkedIn = Boolean(urn || val.includes('linkedin.com') || val.startsWith('urn:li:'));

    currentTargetPost = {
        title: isLinkedIn ? 'منشور مستهدف على LinkedIn' : val.split('\n')[0].slice(0, 80),
        url: val,
        urn: urn,
        is_linkedin_post: isLinkedIn,
        direct_linkedin_url: urn ? `https://www.linkedin.com/feed/update/${urn}` : (val.startsWith('http') ? val : `https://www.linkedin.com/feed/`),
    };

    renderVerifiedPostCard(currentTargetPost);
}

function extractLinkedInUrn(text) {
    if (!text) return '';
    try {
        const unquoted = decodeURIComponent(text);
        const m1 = unquoted.match(/(urn:li:(?:activity|share|ugcPost):\d+)/);
        if (m1) return m1[1];
        const m2 = unquoted.match(/activity[-:]([0-9]{15,25})/);
        if (m2) return `urn:li:activity:${m2[1]}`;
        const m3 = unquoted.match(/ugcPost[-:]([0-9]{15,25})/);
        if (m3) return `urn:li:ugcPost:${m3[1]}`;
        const m4 = unquoted.match(/\/update\/([0-9]{15,25})/);
        if (m4) return `urn:li:activity:${m4[1]}`;
        if (/^\d{15,25}$/.test(unquoted.trim())) {
            return `urn:li:activity:${unquoted.trim()}`;
        }
    } catch (e) {
        // silent
    }
    return '';
}

function renderVerifiedPostCard(post) {
    const card = document.getElementById('verified-post-card');
    const icon = document.getElementById('verified-icon');
    const typeLabel = document.getElementById('verified-type-label');
    const titleElem = document.getElementById('verified-post-title');
    const urnElem = document.getElementById('verified-post-urn');

    const btnLk = document.getElementById('btn-open-direct-linkedin');
    const btnSource = document.getElementById('btn-open-article-source');
    const btnSearch = document.getElementById('btn-open-topic-search');

    if (!card) return;

    if (post.is_linkedin_post) {
        if (icon) icon.textContent = '✅';
        if (typeLabel) typeLabel.textContent = 'منشور رسمي وموثق على LinkedIn';
        if (titleElem) titleElem.textContent = post.title || 'منشور مستهدف على LinkedIn';
        if (urnElem) {
            urnElem.textContent = post.urn || 'رابط LinkedIn صالح';
            urnElem.style.display = 'inline-block';
        }

        if (btnLk) {
            btnLk.href = post.direct_linkedin_url || post.url;
            btnLk.style.display = 'inline-flex';
            btnLk.innerHTML = '<span>🔗 فتح هذا المنشور مباشرة على LinkedIn ↗️</span>';
        }
        if (btnSource) btnSource.style.display = 'none';
        if (btnSearch) btnSearch.style.display = 'none';
    } else {
        if (icon) icon.textContent = '📰';
        if (typeLabel) typeLabel.textContent = 'موضوع قطاعي (أخبار اليوم)';
        if (titleElem) titleElem.textContent = post.title || post.clean_title || 'موضوع تقني';
        if (urnElem) {
            urnElem.textContent = post.sector || 'قطاع تقني';
            urnElem.style.display = 'inline-block';
        }

        if (btnLk) btnLk.style.display = 'none';

        if (btnSource) {
            if (post.source_url) {
                btnSource.href = post.source_url;
                btnSource.style.display = 'inline-flex';
            } else {
                btnSource.style.display = 'none';
            }
        }

        if (btnSearch) {
            if (post.linkedin_search_url) {
                btnSearch.href = post.linkedin_search_url;
                btnSearch.style.display = 'inline-flex';
                btnSearch.innerHTML = `<span>🔍 بحث منشورات (${escapeHtml(post.search_keyword || 'هذا الخبر')}) على LinkedIn ↗️</span>`;
            } else {
                btnSearch.style.display = 'none';
            }
        }
    }

    card.style.display = 'block';
}

function hideVerifiedCard() {
    const card = document.getElementById('verified-post-card');
    if (card) card.style.display = 'none';
}

/* User's Recently Published Posts for 1-Click Testing */
async function loadRealLinkedInPosts() {
    const container = document.getElementById('user-posts-chips-grid');
    if (!container) return;

    try {
        const res = await fetch('/api/comment/real-posts');
        const data = await res.json();

        if (data.success && data.posts && data.posts.length > 0) {
            userRecentPosts = data.posts;
            const realCount = data.posts.filter(p => !p.is_history_record).length;
            const badge = document.getElementById('tab-badge-posts-count');
            if (badge) badge.textContent = `${data.posts.length} منشورات`;

            container.innerHTML = data.posts.map((p, idx) => {
                const isReal = !p.is_history_record && p.urn && !p.urn.includes('history_');
                return `
                <div class="user-post-item-chip ${isReal ? 'chip-real' : 'chip-history'}" onclick="selectUserPostIndex(${idx})" title="${isReal ? 'انقر للتعليق الفوري على هذا المنشور' : 'انقر لفتح هذا المنشور على LinkedIn ونسخ رابطه'}">
                    <div class="chip-post-info">
                        <span class="chip-post-title">${isReal ? '✅' : '📋'} ${escapeHtml(p.title)}</span>
                        <span class="chip-post-timestamp">${p.timestamp || ''}</span>
                    </div>
                    <span class="chip-post-badge ${isReal ? '' : 'badge-history'}">${isReal ? '💬 تعليق فوري' : '🔗 انسخ رابطه'}</span>
                </div>`;
            }).join('');

            if (realCount === 0 && data.posts.length > 0) {
                container.innerHTML += `<div class="history-guide-box">
                    <span class="guide-icon">ℹ️</span>
                    <div>
                        <strong>للتعليق على منشوراتك:</strong> افتح LinkedIn وانسخ رابط المنشور، ثم الصقه في خانة الـ URL أعلاه.
                    </div>
                </div>`;
            }
        } else {
            container.innerHTML = '<div class="empty-state">لا توجد منشورات مسجلة بعد. يمكنك لصق رابط أي منشور في الخانة أعلاه!</div>';
        }
    } catch (e) {
        console.warn('Failed to load real posts:', e);
        container.innerHTML = '<div class="empty-state">تعذر تحميل المنشورات السابقة.</div>';
    }
}

function selectUserPostIndex(idx) {
    const post = userRecentPosts[idx];
    if (!post) return;

    document.querySelectorAll('.user-post-item-chip').forEach((c, i) => {
        if (i === idx) c.classList.add('selected');
        else c.classList.remove('selected');
    });

    const isRealPost = !post.is_history_record && post.urn && !post.urn.includes('history_');

    if (!isRealPost) {
        // This is a history DB record without a real URN - guide user to open LinkedIn and copy URL
        const linkedinSearchUrl = `https://www.linkedin.com/in/me/recent-activity/all/`;
        showToast('هذا المنشور من السجل التاريخي - افتح LinkedIn وانسخ رابط المنشور ثم الصقه في خانة URL', 'warning', 5000);
        window.open(linkedinSearchUrl, '_blank');
        return;
    }

    const input = document.getElementById('target-post-url-input');
    const inputRow = document.getElementById('target-input-row');
    const quickList = document.getElementById('user-posts-quick-list');

    // Switch view back to input mode displaying selected post
    if (inputRow) inputRow.style.display = 'flex';
    if (quickList) quickList.style.display = 'none';

    document.querySelectorAll('.source-chip').forEach(c => c.classList.remove('active'));
    const chipUrl = document.getElementById('chip-src-url');
    if (chipUrl) chipUrl.classList.add('active');

    const cleanUrl = post.url || (post.urn ? `https://www.linkedin.com/feed/update/${post.urn}` : '');
    if (input) input.value = cleanUrl;

    currentTargetPost = {
        title: post.title,
        url: cleanUrl,
        urn: post.urn,
        is_linkedin_post: true,
        direct_linkedin_url: cleanUrl,
    };

    renderVerifiedPostCard(currentTargetPost);
    showToast(`✅ تم تحميل المنشور: "${post.title.slice(0, 45)}..." - جاهز للتعليق المباشر!`, 'success', 3000);
}

/* Comment Method Switcher: Manual vs AI */
function switchComposerMethod(method) {
    currentCommentMethod = method;
    const optManual = document.getElementById('opt-method-manual');
    const optAi = document.getElementById('opt-method-ai');
    const aiRow = document.getElementById('ai-trigger-row');
    const label = document.getElementById('editor-field-label');
    const langBadge = document.getElementById('editor-lang-badge');

    if (method === 'ai') {
        if (optManual) optManual.classList.remove('active');
        if (optAi) optAi.classList.add('active');
        if (aiRow) aiRow.style.display = 'flex';
        if (label) label.textContent = '🤖 نص التعليق التنفيذي المولّد بالذكاء الاصطناعي (CTO Persona):';
        if (langBadge) {
            langBadge.textContent = '🇬🇧 صياغة إنجليزية تنفيذية معتمدة';
            langBadge.className = 'badge-pill pill-purple';
        }
        // If textarea is currently empty, auto-generate
        const textarea = document.getElementById('comment-body-textarea');
        if (textarea && !textarea.value.trim()) {
            generateAiCommentDraft();
        }
    } else {
        if (optAi) optAi.classList.remove('active');
        if (optManual) optManual.classList.add('active');
        if (aiRow) aiRow.style.display = 'none';
        if (label) label.textContent = '✍️ نص تعليقك المخصص (Manual):';
        if (langBadge) {
            langBadge.textContent = '🌐 حرية الكتابة بالعربية أو الإنجليزية';
            langBadge.className = 'badge-pill pill-blue';
        }
    }
}

/* AI Comment Generation */
async function generateAiCommentDraft() {
    const loadingBox = document.getElementById('comment-loading-box');
    const textarea = document.getElementById('comment-body-textarea');
    const btnGen = document.getElementById('btn-generate-ai-comment');

    if (btnGen) btnGen.disabled = true;
    if (loadingBox) loadingBox.style.display = 'flex';

    const payload = {
        target_url: currentTargetPost ? currentTargetPost.url : '',
        target_title: currentTargetPost ? currentTargetPost.title : '',
        target_text: currentTargetPost ? currentTargetPost.title : '',
    };

    try {
        const resp = await fetch('/api/comment/draft', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        const data = await resp.json();
        if (loadingBox) loadingBox.style.display = 'none';
        if (btnGen) btnGen.disabled = false;

        if (data.success && data.comment_text) {
            if (textarea) {
                textarea.value = data.comment_text;
                updateCommentCounters();
            }
            showToast('تمت صياغة التعليق التنفيذي بالذكاء الاصطناعي بنجاح!', 'success', 3000);
        } else {
            showToast('تعذر توليد الصياغة، يرجى كتابة تعليقك يدوياً.', 'warning', 3500);
        }
    } catch (err) {
        if (loadingBox) loadingBox.style.display = 'none';
        if (btnGen) btnGen.disabled = false;
        showToast(`خطأ في توليد التعليق: ${err.message}`, 'error', 4000);
    }
}

function updateCommentCounters() {
    const textarea = document.getElementById('comment-body-textarea');
    const text = textarea ? textarea.value.trim() : '';

    const words = text ? text.split(/\s+/).filter(Boolean).length : 0;
    const chars = text.length;

    const wordsElem = document.getElementById('counter-words');
    const charsElem = document.getElementById('counter-chars');

    if (wordsElem) wordsElem.textContent = words;
    if (charsElem) charsElem.textContent = chars;
}

function insertSnippet(snippet) {
    const textarea = document.getElementById('comment-body-textarea');
    if (!textarea) return;
    const val = textarea.value;
    if (val && !val.endsWith(' ')) {
        textarea.value += ' ' + snippet;
    } else {
        textarea.value += snippet;
    }
    textarea.focus();
    updateCommentCounters();
}

function clearCommentComposer() {
    const textarea = document.getElementById('comment-body-textarea');
    if (textarea) textarea.value = '';
    const input = document.getElementById('target-post-url-input');
    if (input) input.value = '';
    hideVerifiedCard();
    currentTargetPost = null;
    updateCommentCounters();
    const alertBox = document.getElementById('comment-alert-box');
    if (alertBox) alertBox.style.display = 'none';
    showToast('تمت إعادة تعيين محرر التعليقات.', 'info', 2000);
}

/* Execute Publish Comment Live */
async function executePublishComment() {
    const textarea = document.getElementById('comment-body-textarea');
    const alertBox = document.getElementById('comment-alert-box');
    const btn = document.getElementById('btn-execute-comment');

    const commentText = textarea ? textarea.value.trim() : '';
    if (!commentText) {
        showToast('يرجى كتابة نص التعليق أولاً قبل الإرسال!', 'warning', 3000);
        if (textarea) textarea.focus();
        return;
    }

    if (!currentTargetPost || !currentTargetPost.url) {
        showToast('يرجى تحديد أو لصق رابط المنشور المستهدف على LinkedIn!', 'warning', 3500);
        return;
    }

    btn.disabled = true;
    btn.innerHTML = '<span class="spinner" style="width:16px;height:16px;border-width:2px;"></span> جاري نشر التعليق على LinkedIn...';
    if (alertBox) alertBox.style.display = 'none';

    try {
        const resp = await fetch('/api/comment/publish', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                target_urn: currentTargetPost.urn || currentTargetPost.url,
                comment_text: commentText,
                post_title: currentTargetPost.title || ''
            })
        });

        const result = await resp.json();
        btn.disabled = false;
        btn.innerHTML = '<span class="btn-icon">💬</span><span class="btn-text">علق الآن على المنشور في LinkedIn</span>';

        if (result.success) {
            const viewUrl = result.public_url || (currentTargetPost.urn ? `https://www.linkedin.com/feed/update/${currentTargetPost.urn}` : 'https://www.linkedin.com/feed/');

            if (alertBox) {
                alertBox.className = 'comment-alert-box success';
                alertBox.innerHTML = `
                    <div style="font-weight: 700; font-size: 15px; margin-bottom: 6px;">🎉 تم نشر تعليقك بنجاح وحياً على LinkedIn!</div>
                    <div style="font-size: 13px; margin-bottom: 12px; color: #e2e8f0;">
                        📌 المنشور المستهدف: <strong>${escapeHtml(currentTargetPost.title)}</strong>
                    </div>
                    <a href="${viewUrl}" target="_blank" class="btn btn-secondary" style="display: inline-flex; align-items: center; gap: 6px; padding: 8px 18px; font-size: 13px;">
                        🔗 اضغط هنا لفتح المنشور على LinkedIn ورؤية تعليقك منشوراً الآن ↗️
                    </a>
                `;
                alertBox.style.display = 'block';
                alertBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            }

            showToast('تم نشر التعليق بنجاح على LinkedIn! 🎉', 'success', 5000);
            pollDashboardStats();
            loadCommentSettingsAndHistory();
        } else {
            if (alertBox) {
                alertBox.className = 'comment-alert-box error';
                alertBox.innerHTML = `
                    <div style="font-weight: 700; margin-bottom: 4px;">⚠️ تنبيه أثناء النشر:</div>
                    <div style="font-size: 13px;">${result.error || 'تعذر إرسال التعليق إلى LinkedIn.'}</div>
                `;
                alertBox.style.display = 'block';
            }
            showToast(result.error || 'تعذر نشر التعليق. تحقق من الـ Access Token أو رابط المنشور.', 'error', 5000);
        }
    } catch (err) {
        btn.disabled = false;
        btn.innerHTML = '<span class="btn-icon">💬</span><span class="btn-text">علق الآن على المنشور في LinkedIn</span>';
        if (alertBox) {
            alertBox.className = 'comment-alert-box error';
            alertBox.innerHTML = `<div>❌ خطأ في الاتصال: ${err.message}</div>`;
            alertBox.style.display = 'block';
        }
        showToast(`خطأ في الاتصال: ${err.message}`, 'error', 4000);
    }
}

async function loadCommentSettingsAndHistory() {
    try {
        const resp = await fetch('/api/comment/settings');
        const data = await resp.json();

        // Update toggle state
        const toggle = document.getElementById('auto-comment-toggle');
        const statusText = document.getElementById('auto-comment-status-text');
        if (toggle && data.auto_comment_enabled !== undefined) {
            toggle.checked = data.auto_comment_enabled;
        }
        if (statusText) {
            statusText.textContent = data.auto_comment_enabled ? 'التعليق الآلي: نشط 🟢' : 'التعليق الآلي: بانتظار تأكيدك ⚪';
            statusText.className = data.auto_comment_enabled ? 'auto-status-indicator active' : 'auto-status-indicator';
        }

        // Render comments audit history
        const wrapper = document.getElementById('comments-history-table-wrapper');
        if (wrapper && data.history && data.history.length > 0) {
            wrapper.innerHTML = data.history.map(item => `
                <div class="audit-comment-item">
                    <div class="audit-info">
                        <div class="audit-target-title">${escapeHtml(item.post_title || item.target_urn || 'منشور قطاعي')}</div>
                        <div class="audit-text-snippet">💬 "${escapeHtml(item.comment_text || '')}"</div>
                    </div>
                    <div class="audit-meta">
                        <span class="audit-time">📅 ${item.timestamp || 'مؤخراً'}</span>
                        ${item.public_url ? `
                        <a href="${item.public_url}" target="_blank" class="btn-audit-view">
                            عرض في LinkedIn ↗️
                        </a>` : ''}
                    </div>
                </div>
            `).join('');
        }
    } catch (e) {
        console.debug('Failed to load comment settings:', e);
    }
}

async function toggleAutoComment(checkbox) {
    const isEnabled = checkbox.checked;
    const statusText = document.getElementById('auto-comment-status-text');

    if (statusText) {
        statusText.textContent = isEnabled ? 'التعليق الآلي: نشط 🟢' : 'التعليق الآلي: بانتظار تأكيدك ⚪';
        statusText.className = isEnabled ? 'auto-status-indicator active' : 'auto-status-indicator';
    }

    try {
        await fetch('/api/comment/toggle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: isEnabled })
        });
        showToast(isEnabled ? 'تم تفعيل التعليق الآلي المجدول 🟢' : 'تم إيقاف التعليق الآلي ⚪', 'info', 2500);
    } catch (e) {
        checkbox.checked = !isEnabled;
        showToast('تعذر تغيير حالة التعليق الآلي.', 'error', 3000);
    }
}

/* ==========================================================================
   4. Sector Radar (Tab 3) Controller
   ========================================================================== */
async function loadSectorRadarTopics(force = false) {
    const refreshBtn = document.getElementById('btn-refresh-radar');
    if (refreshBtn) refreshBtn.classList.add('spinning');

    try {
        const url = force ? `/api/comment/trending-today?t=${Date.now()}` : '/api/comment/trending-today';
        const res = await fetch(url);
        const data = await res.json();

        if (refreshBtn) refreshBtn.classList.remove('spinning');

        if (data.success && data.topics) {
            allRadarTopics = data.topics;
            renderRadarGrid(allRadarTopics);
        }
    } catch (e) {
        if (refreshBtn) refreshBtn.classList.remove('spinning');
        console.warn('Radar fetch failed:', e);
    }
}

function filterRadarSector(sectorCode) {
    activeSectorFilter = sectorCode;
    document.querySelectorAll('.sector-chip').forEach(c => {
        if (c.getAttribute('data-sector') === sectorCode) {
            c.classList.add('active');
        } else {
            c.classList.remove('active');
        }
    });

    onRadarSearchInput();
}

function onRadarSearchInput() {
    const searchInput = document.getElementById('radar-search-input');
    const query = searchInput ? searchInput.value.trim().toLowerCase() : '';

    let filtered = allRadarTopics;

    // Filter by sector
    if (activeSectorFilter && activeSectorFilter !== 'all') {
        filtered = filtered.filter(t => (t.sector_code || '').toLowerCase() === activeSectorFilter.toLowerCase());
    }

    // Filter by search query
    if (query) {
        filtered = filtered.filter(t => 
            (t.title || '').toLowerCase().includes(query) ||
            (t.clean_title || '').toLowerCase().includes(query) ||
            (t.summary || '').toLowerCase().includes(query) ||
            (t.source || '').toLowerCase().includes(query)
        );
    }

    renderRadarGrid(filtered);
}

function renderRadarGrid(topics) {
    const grid = document.getElementById('radar-topics-grid');
    if (!grid) return;

    if (!topics || topics.length === 0) {
        grid.innerHTML = '<div class="empty-state">لا توجد أخبار مطابقة لمعايير البحث في هذا القطاع حالياً.</div>';
        return;
    }

    grid.innerHTML = topics.map((topic, idx) => {
        const sectorBadge = topic.sector_badge || topic.sector || 'FinTech / PropTech';
        const realIdx = allRadarTopics.indexOf(topic);

        return `
            <div class="radar-topic-card">
                <div>
                    <div class="radar-topic-top">
                        <span class="radar-sector-badge">${escapeHtml(sectorBadge)}</span>
                        <span class="radar-source-text">📰 ${escapeHtml(topic.source || 'أخبار اليوم')}</span>
                    </div>
                    <h4 class="radar-topic-headline" title="${escapeHtml(topic.title)}">
                        ${escapeHtml(topic.clean_title || topic.title)}
                    </h4>
                    <p class="radar-topic-summary">${escapeHtml(topic.summary || '')}</p>
                </div>

                <div class="radar-topic-actions">
                    <button type="button" class="btn-radar-act btn-radar-comment" onclick="loadTopicIntoCommenter(${realIdx})" title="تحميل هذا الخبر في مركز التعليق المباشر">
                        💬 علق على هذا الموضوع
                    </button>
                    ${topic.source_url ? `
                    <a href="${topic.source_url}" target="_blank" class="btn-radar-act btn-radar-source" title="قراءة الخبر الأصلي من موقع المصدر مباشرة">
                        📰 المصدر ↗️
                    </a>` : ''}
                    ${topic.linkedin_search_url ? `
                    <a href="${topic.linkedin_search_url}" target="_blank" class="btn-radar-act btn-radar-search" title="ابحث عن نقاشات هذا الخبر في LinkedIn لنسخ رابط أي منشور والتعليق عليه">
                        🔍 بحث LinkedIn ↗️
                    </a>` : ''}
                </div>
            </div>
        `;
    }).join('');
}

function loadTopicIntoCommenter(topicIndex) {
    const topic = allRadarTopics[topicIndex];
    if (!topic) return;

    // Switch to comment tab
    switchMainTab('tab-comment');

    const input = document.getElementById('target-post-url-input');
    const inputRow = document.getElementById('target-input-row');
    const quickList = document.getElementById('user-posts-quick-list');

    if (inputRow) inputRow.style.display = 'flex';
    if (quickList) quickList.style.display = 'none';

    document.querySelectorAll('.source-chip').forEach(c => c.classList.remove('active'));
    const chipRadar = document.getElementById('chip-src-radar');
    if (chipRadar) chipRadar.classList.add('active');

    if (input) input.value = topic.clean_title || topic.title;

    currentTargetPost = {
        title: topic.clean_title || topic.title,
        clean_title: topic.clean_title,
        url: topic.source_url || topic.title,
        source_url: topic.source_url,
        linkedin_search_url: topic.linkedin_search_url,
        search_keyword: topic.search_keyword,
        sector: topic.sector,
        is_linkedin_post: false,
    };

    renderVerifiedPostCard(currentTargetPost);

    // Prompt user to choose method or generate AI
    if (currentCommentMethod === 'ai') {
        generateAiCommentDraft();
    } else {
        const textarea = document.getElementById('comment-body-textarea');
        if (textarea) textarea.focus();
    }

    showToast(`تم تحميل الموضوع: "${(topic.clean_title || topic.title).slice(0, 40)}..."`, 'info', 3000);
}

function loadPostForComment(title, postId) {
    switchMainTab('tab-comment');
    // Clear input so user knows they need to paste the real LinkedIn URL
    const input = document.getElementById('target-post-url-input');
    if (input) input.value = '';

    // Mark as history record - needs real URL from user
    currentTargetPost = null;

    // Switch to URL mode
    switchCommentSourceMode('url');

    // Show a helpful guide card instead of a fake post card
    const card = document.getElementById('verified-post-card');
    const icon = document.getElementById('verified-icon');
    const typeLabel = document.getElementById('verified-type-label');
    const titleElem = document.getElementById('verified-post-title');
    const urnElem = document.getElementById('verified-post-urn');
    const btnLk = document.getElementById('btn-open-direct-linkedin');
    const btnSource = document.getElementById('btn-open-article-source');
    const btnSearch = document.getElementById('btn-open-topic-search');

    if (card) {
        if (icon) icon.textContent = '📋';
        if (typeLabel) typeLabel.textContent = 'منشور من السجل التاريخي (يتطلب رابطاً حقيقياً)';
        if (titleElem) titleElem.textContent = title;
        if (urnElem) {
            urnElem.textContent = '⚠️ يرجى نسخ رابط هذا المنشور من LinkedIn ولصقه في الخانة أعلاه';
            urnElem.style.color = '#f59e0b';
        }
        if (btnLk) {
            btnLk.href = 'https://www.linkedin.com/in/me/recent-activity/all/';
            btnLk.style.display = 'inline-flex';
            btnLk.innerHTML = '<span>🔗 فتح منشوراتي على LinkedIn لنسخ الرابط ↗️</span>';
        }
        if (btnSource) btnSource.style.display = 'none';
        if (btnSearch) btnSearch.style.display = 'none';
        card.style.display = 'block';
    }

    showToast(`📋 افتح LinkedIn وانسخ رابط المنشور "${title.slice(0, 35)}..." ثم الصقه في الخانة أعلاه`, 'warning', 6000);
}

/* ==========================================================================
   5. Overview Tab Handlers (Publish Now & Queue)
   ========================================================================== */
async function triggerPublishNow() {
    if (isPublishing) return;
    isPublishing = true;

    const btn = document.getElementById('btn-publish-now');
    const progressBox = document.getElementById('publish-progress-box');
    const statusText = document.getElementById('progress-status-text');
    const barFill = document.getElementById('progress-bar-fill');
    const alertBox = document.getElementById('result-alert-box');

    btn.disabled = true;
    if (alertBox) alertBox.style.display = 'none';
    if (progressBox) progressBox.style.display = 'block';

    const updateStep = (stepNum, text, percent) => {
        if (statusText) statusText.textContent = text;
        if (barFill) barFill.style.width = percent + '%';
        document.querySelectorAll('.progress-steps .step').forEach((s, idx) => {
            if (idx < stepNum) s.className = 'step active';
            else s.className = 'step';
        });
    };

    updateStep(1, 'جاري فحص الخلاصات وجلب أحدث خبر قطاعي موثوق...', 25);

    const t1 = setTimeout(() => updateStep(2, 'جاري صياغة المنشور المعماري بالذكاء الاصطناعي...', 50), 3500);
    const t2 = setTimeout(() => updateStep(3, 'جاري تصميم بطاقة الخبر الصحفية فائقة الجودة...', 75), 9000);
    const t3 = setTimeout(() => updateStep(4, 'جاري النشر المباشر على LinkedIn...', 90), 16000);

    try {
        const resp = await fetch('/api/publish-now', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' }
        });

        clearTimeout(t1);
        clearTimeout(t2);
        clearTimeout(t3);

        const result = await resp.json();
        updateStep(4, 'اكتمل النشر على LinkedIn بنجاح!', 100);

        setTimeout(() => {
            if (progressBox) progressBox.style.display = 'none';
            btn.disabled = false;
            isPublishing = false;

            if (result.success) {
                const postUrl = result.linkedin && result.linkedin.public_url ? result.linkedin.public_url : 'https://www.linkedin.com/feed/';
                if (alertBox) {
                    alertBox.className = 'result-alert-box success';
                    alertBox.innerHTML = `
                        <div style="font-weight: 700; margin-bottom: 6px;">🎉 تم النشر بنجاح على LinkedIn وتيليجرام!</div>
                        <div style="font-size: 13px; margin-bottom: 8px;">📌 <strong>الخبر:</strong> ${escapeHtml(result.article_title || '')}</div>
                        <a href="${postUrl}" target="_blank" class="btn btn-secondary" style="padding: 6px 16px; font-size: 12px; display: inline-flex;">
                            🔗 عرض المنشور المنشور الآن على LinkedIn ↗️
                        </a>
                    `;
                    alertBox.style.display = 'block';
                }
                showToast('تم النشر بنجاح على LinkedIn!', 'success', 5000);
                refreshHistory();
                refreshQueue();
                pollDashboardStats();
                loadRealLinkedInPosts();
            } else {
                if (alertBox) {
                    alertBox.className = 'result-alert-box error';
                    alertBox.innerHTML = `<div>⚠️ تنبيه أثناء النشر: ${result.error || 'تعذر استكمال النشر'}</div>`;
                    alertBox.style.display = 'block';
                }
                showToast('فشل النشر التلقائي: ' + (result.error || ''), 'error', 5000);
            }
        }, 1200);

    } catch (err) {
        clearTimeout(t1);
        clearTimeout(t2);
        clearTimeout(t3);
        if (progressBox) progressBox.style.display = 'none';
        btn.disabled = false;
        isPublishing = false;
        if (alertBox) {
            alertBox.className = 'result-alert-box error';
            alertBox.innerHTML = `<div>❌ خطأ في الاتصال: ${err.message}</div>`;
            alertBox.style.display = 'block';
        }
        showToast('خطأ في الاتصال بالخادم.', 'error', 4000);
    }
}

async function triggerPublishTelegram() {
    if (isPublishing) return;
    isPublishing = true;
    const btn = document.getElementById('btn-publish-telegram');
    btn.disabled = true;

    try {
        const resp = await fetch('/api/publish-telegram', { method: 'POST' });
        const result = await resp.json();
        btn.disabled = false;
        isPublishing = false;

        if (result.success) {
            showToast('تم النشر الفوري على قناة تيليجرام بنجاح! ✈️', 'success', 4000);
        } else {
            showToast('فشل النشر على تيليجرام: ' + (result.error || ''), 'error', 4000);
        }
    } catch (e) {
        btn.disabled = false;
        isPublishing = false;
        showToast('خطأ في الاتصال بالخادم.', 'error', 4000);
    }
}

async function refreshQueue() {
    try {
        const resp = await fetch('/api/queue');
        const data = await resp.json();
        const list = document.getElementById('news-queue-list');
        if (!list) return;

        if (!data.articles || data.articles.length === 0) {
            list.innerHTML = '<div class="empty-state">لا توجد مقالات غير مقروءة حالياً.</div>';
            return;
        }

        list.innerHTML = data.articles.slice(0, 5).map(item => `
            <div class="queue-item">
                <div class="queue-meta">
                    <span class="queue-source">${escapeHtml(item.source)}</span>
                    <span class="queue-score">🎯 نقاط الأهمية: ${item.score}</span>
                </div>
                <h4 class="queue-title">${escapeHtml(item.title)}</h4>
            </div>
        `).join('');
        showToast('تم تحديث قائمة الأخبار المجهزة.', 'info', 2000);
    } catch (e) {
        console.warn('Queue refresh failed:', e);
    }
}

async function refreshHistory() {
    try {
        const resp = await fetch('/api/history');
        const data = await resp.json();
        const list = document.getElementById('history-list');
        if (!list) return;

        if (!data.history || data.history.length === 0) {
            list.innerHTML = '<div class="empty-state">لم يتم تسجيل منشورات سابقة بعد.</div>';
            return;
        }

        list.innerHTML = data.history.slice(0, 6).map(post => `
            <div class="history-item">
                <div class="history-badge">تم النشر ✓</div>
                <div class="history-content">
                    <h4 class="history-title">${escapeHtml(post.title)}</h4>
                    <div class="history-footer">
                        <span class="history-date">📅 ${escapeHtml(post.published_at)}</span>
                        <button type="button" class="btn-history-test" onclick="loadPostForComment('${escapeHtml(post.title).replace(/'/g, "\\'")}', '${post.id}')">
                            💬 علق على هذا المنشور
                        </button>
                    </div>
                </div>
            </div>
        `).join('');
    } catch (e) {
        console.warn('History refresh failed:', e);
    }
}

/* ==========================================================================
   6. Settings Tab (Scheduler & Token Persistence)
   ========================================================================== */
function initScheduleChips() {
    const chips = document.querySelectorAll('.time-chip');
    activeScheduleTimes = Array.from(chips).map(c => c.getAttribute('data-time')).filter(Boolean);
}

async function toggleScheduler(checkbox) {
    const isEnabled = checkbox.checked;
    try {
        await fetch('/api/schedule', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ times: activeScheduleTimes, enabled: isEnabled })
        });
        showToast(isEnabled ? 'الجدولة التلقائية: مفعلة 🟢' : 'الجدولة التلقائية: معطلة ⚪', 'info', 2500);
    } catch (e) {
        checkbox.checked = !isEnabled;
        showToast('فشل تعديل حالة الجدولة.', 'error', 3000);
    }
}

function removeTimeSlot(timeVal) {
    activeScheduleTimes = activeScheduleTimes.filter(t => t !== timeVal);
    renderTimeChips();
    saveScheduleToServer();
}

function addTimeSlot() {
    const input = document.getElementById('new-slot-input');
    const val = input ? input.value : '';
    if (!val) return;
    if (!activeScheduleTimes.includes(val)) {
        activeScheduleTimes.push(val);
        activeScheduleTimes.sort();
        renderTimeChips();
        saveScheduleToServer();
        showToast(`تمت إضافة الموعد: ${val}`, 'success', 2000);
    }
}

function applyGrowthStrategy() {
    activeScheduleTimes = ['08:45', '13:15', '18:45'];
    renderTimeChips();
    saveScheduleToServer();
    showToast('تم تطبيق استراتيجية النمو الثلاثية (08:45 • 13:15 • 18:45)', 'success', 3000);
}

function renderTimeChips() {
    const container = document.getElementById('time-slots-container');
    if (!container) return;
    container.innerHTML = activeScheduleTimes.map(t => `
        <div class="time-chip" data-time="${t}">
            <span class="time-value">${t}</span>
            <button class="chip-remove" onclick="removeTimeSlot('${t}')">×</button>
        </div>
    `).join('');
}

async function saveScheduleToServer() {
    const toggle = document.getElementById('scheduler-toggle');
    const isEnabled = toggle ? toggle.checked : true;
    try {
        await fetch('/api/schedule', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ times: activeScheduleTimes, enabled: isEnabled })
        });
    } catch (e) {
        console.warn('Save schedule failed:', e);
    }
}

function toggleTokenVisibility() {
    const input = document.getElementById('linkedin-token-input');
    if (input) {
        input.type = input.type === 'password' ? 'text' : 'password';
    }
}

async function saveLinkedInToken() {
    const input = document.getElementById('linkedin-token-input');
    const alertBox = document.getElementById('token-result-alert');
    const token = input ? input.value.trim() : '';

    if (!token) {
        showToast('يرجى إدخال الـ Access Token أولاً.', 'warning', 3000);
        return;
    }

    try {
        const resp = await fetch('/api/save-linkedin-token', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ access_token: token })
        });

        const res = await resp.json();
        if (alertBox) {
            alertBox.style.display = 'block';
            if (res.success) {
                alertBox.className = 'token-result-alert success';
                alertBox.textContent = `✅ ${res.message} (معرف الحساب: ${res.person_urn || 'موثق'})`;
                showToast('تم حفظ وفحص LinkedIn Token بنجاح دائم في .env!', 'success', 4000);
                pollSystemStatus();
                pollDashboardStats();
            } else {
                alertBox.className = 'token-result-alert error';
                alertBox.textContent = `⚠️ ${res.error}`;
                showToast('فشل فحص صلاحية الـ Token.', 'error', 4000);
            }
        }
    } catch (e) {
        showToast(`خطأ في حفظ الـ Token: ${e.message}`, 'error', 4000);
    }
}

/* ==========================================================================
   7. Toast Notification Utility
   ========================================================================== */
function showToast(message, type = 'info', duration = 3500) {
    const container = document.getElementById('toast-container');
    if (!container) return;

    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;

    let icon = 'ℹ️';
    if (type === 'success') icon = '✅';
    else if (type === 'error') icon = '❌';
    else if (type === 'warning') icon = '⚠️';

    toast.innerHTML = `<span>${icon}</span><span>${escapeHtml(message)}</span>`;
    container.appendChild(toast);

    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateY(10px)';
        toast.style.transition = 'all 0.3s ease';
        setTimeout(() => toast.remove(), 300);
    }, duration);
}

function escapeHtml(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}
