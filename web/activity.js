(() => {
  const $ = () => window.App;
  const e = (value) => $().escape(String(value ?? ""));
  const name = (state, id) => state.users?.find(user => user.id === id)?.name || "Campus member";
  const point = (state, id) => state.spots?.find(spot => spot.id === id)?.name || id || "To be agreed";
  const item = (state, id) => state.listings?.find(listing => listing.id === id)?.title || "Item";
  const label = (value) => ({pending:"Pending", accepted:"Accepted", borrowed:"On loan", declined:"Declined", cancelled:"Cancelled", returned:"Returned", open:"Open", closed:"Closed", matched:"Matched", scheduled:"Scheduled", due_soon:"Due soon", due_today:"Due today", overdue:"Overdue", active:"Active", suspended:"Suspended", lost:"Lost", held:"Deposit held", refunded:"Deposit returned", partial:"Deposit partly kept", forfeited:"Deposit kept"}[value] || value);
  const day = (value) => {
    if (!value) return "";
    const date = new Date(value.length === 10 ? value + "T00:00:00" : value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleDateString(undefined, {month:"short",day:"numeric",year:"numeric"});
  };
  const headings = {
    activity: ["My activity", "Track your requests, exchanges, and past loans."],
    messages: ["Messages", "Coordinate pickup and return in your exchange conversations."],
    notifications: ["Notifications", "Updates about your requests, offers, and loans."],
    profile: ["Profile", ""],
    admin: ["Campus administration", "Manage members, reports, and campus settings."],
    pickup: ["Pickup locations", "Use designated public campus spots for your exchanges."],
    locations: ["Pickup locations", "Use designated public campus spots for your exchanges."]
  };
  const empty = text => '<p class="act-empty">' + e(text) + '</p>';
  const badge = (status) => '<span class="act-badge act-badge--' + e(status) + '">' + e(label(status)) + '</span>';
  const button = (type, field, id, text, primary = false) => '<button type="button" class="btn' + (primary ? ' btn-primary' : '') + '" data-act="' + e(type) + '" data-field="' + e(field) + '" data-id="' + e(id) + '">' + e(text) + '</button>';
  const link = (view, field, id, text) => '<button type="button" class="act-link" data-act-view="' + e(view) + '" data-field="' + e(field) + '" data-id="' + e(id) + '">' + e(text) + '</button>';

  let activityTab = "borrowing";
  let adminTab = "members";
  let selectedLoan = "";
  let editProfile = false;
  const history = ["returned","cancelled","declined","lost"];
  const record = (rec) => {
    rec = rec || {onTime:0, late:0, lost:0};
    const total = rec.onTime + rec.late + rec.lost;
    return total ? e(rec.onTime) + " of " + e(total) + " returned on time" + (rec.lost ? " · " + e(rec.lost) + " lost" : "") : "No returns yet";
  };
  const depositLine = (loan) => {
    const points = Number(loan.depositPoints) || 0;
    if (!points) return "No deposit";
    if (loan.depositStatus === "held") return points + " points held";
    if (loan.depositStatus === "refunded") return points + " points returned";
    if (loan.depositStatus === "partial" || loan.depositStatus === "forfeited") return e(loan.depositRefunded) + " of " + points + " points returned";
    return points + " points";
  };

  function loanCard(state, loan) {
    const mine = state.user.id;
    const lender = loan.lenderId === mine;
    const other = lender ? loan.borrowerId : loan.lenderId;
    const action = (type, text, primary = false) => button(type,"loanId",loan.id,text,primary);
    const photos = loan.photos || [];
    const ratings = loan.ratings || [];
    const parts = [];
    if (loan.status === "pending") {
      if (lender) parts.push(action("accept_loan","Accept",true),action("decline_loan","Decline"));
      else parts.push(action("cancel_loan","Cancel request"));
    }
    if (loan.status === "accepted") {
      if (lender) parts.push(action("handover","Confirm handover",true));
      parts.push(action("cancel_loan","Cancel exchange"));
    }
    if (loan.status === "borrowed" && lender) parts.push(action("return_loan","Confirm return",true));
    const issueForm = loan.status === "borrowed" && lender ? '<details><summary>Returned with a problem?</summary><form class="act-form" data-form="return_loan" data-id="' + e(loan.id) + '"><label>What is wrong with the item? The deposit stays on hold until a moderator decides.<textarea name="issue" required maxlength="1000"></textarea></label><button class="btn">Confirm return and report problem</button></form></details>' : '';
    const borrowerInfo = lender && ["pending","accepted","borrowed"].includes(loan.status) ? '<p class="act-note">Borrower record: ' + record(loan.borrowerRecord) + '</p>' : '';
    parts.push(link("messages","loanId",loan.id,"Open messages"));
    const photoForm = ["accepted","borrowed","returned"].includes(loan.status) ? '<form class="act-form act-inline" data-form="add_photo" data-id="' + e(loan.id) + '"><label>Condition photo<input type="file" name="photo" accept="image/jpeg,image/png,image/webp" required></label><label>Stage<select name="stage">' + (loan.status !== "returned" ? '<option value="handover">Handover</option>' : '') + (loan.status !== "accepted" ? '<option value="return"' + (loan.status === "borrowed" ? " selected" : "") + '>Return</option>' : '') + '</select></label><button class="btn">Upload photo</button></form>' : '';
    const photoList = photos.length ? '<div class="act-photos">' + photos.map(photo => '<figure><img src="' + e(photo.url || photo.photo) + '" alt="' + e(photo.stage) + ' condition photo" loading="lazy"><figcaption>' + e(photo.stage === "return" ? "Return" : "Handover") + '</figcaption></figure>').join("") + '</div>' : '';
    const reviewForm = loan.status === "returned" && !ratings.some(rating => rating.reviewerId === mine) ? '<details><summary>Leave a review</summary><form class="act-form" data-form="rate" data-id="' + e(loan.id) + '"><label>Rating<select name="score"><option value="5">5 stars</option><option value="4">4 stars</option><option value="3">3 stars</option><option value="2">2 stars</option><option value="1">1 star</option></select></label><label>Comment<textarea name="comment" maxlength="500"></textarea></label><button class="btn">Submit review</button></form></details>' : '';
    const reportForm = loan.disputeState !== "open" ? '<details><summary>Report a problem</summary><form class="act-form" data-form="report" data-id="' + e(loan.id) + '"><label>What happened?<textarea name="reason" required maxlength="1000"></textarea></label><button class="btn">Submit report</button></form></details>' : '';
    return '<article class="card act-card"><div class="act-card-top"><div><h3>' + e(item(state,loan.itemId)) + '</h3><p>' + (lender ? "Borrower" : "Lender") + ' · ' + link("profile","userId",other,name(state,other)) + '</p></div><div class="act-actions">' + badge(loan.status) + (loan.status === "borrowed" && loan.dueState && loan.dueState !== "scheduled" ? badge(loan.dueState) : '') + '</div></div><dl class="act-facts"><div><dt>Start</dt><dd>' + e(day(loan.startDate) || "—") + '</dd></div><div><dt>Due</dt><dd>' + e(day(loan.dueDate) || "—") + '</dd></div><div><dt>Pickup</dt><dd>' + e(point(state,loan.pickupPoint)) + '</dd></div><div><dt>Deposit</dt><dd>' + depositLine(loan) + '</dd></div>' + (loan.otherUsn ? '<div><dt>' + (lender ? "Borrower" : "Lender") + ' USN</dt><dd>' + e(loan.otherUsn) + '</dd></div>' : '') + '</dl>' + borrowerInfo + (loan.lateDays ? '<p class="act-attention">Returned ' + e(loan.lateDays) + ' day' + (loan.lateDays === 1 ? '' : 's') + ' late.</p>' : '') + (loan.disputeState === "open" ? '<p class="act-attention">Problem reported. Campus administration is reviewing it' + (loan.depositStatus === "held" ? ', and the deposit is on hold' : '') + '.</p>' : '') + (loan.message ? '<p class="act-note">' + e(loan.message) + '</p>' : '') + '<div class="act-actions">' + parts.join("") + '</div>' + issueForm + photoList + (photoForm ? '<details><summary>Add a condition photo</summary>' + photoForm + '</details>' : '') + reviewForm + reportForm + '</article>';
  }

  function offerCard(state, offer) {
    const incoming = offer.borrowerId === state.user.id;
    const actions = offer.status !== "pending" ? "" : incoming ? button("accept_offer","offerId",offer.id,"Accept offer",true) + button("decline_offer","offerId",offer.id,"Decline") : button("cancel_offer","offerId",offer.id,"Withdraw offer");
    return '<div class="act-offer"><div><strong>' + e(item(state,offer.itemId)) + '</strong><span> · ' + e(name(state,incoming ? offer.lenderId : offer.borrowerId)) + '</span>' + (offer.message ? '<p>' + e(offer.message) + '</p>' : '') + '</div><div class="act-actions">' + badge(offer.status) + actions + '</div></div>';
  }

  function renderActivity(state) {
    if (!state.user) return empty("Sign in to view your activity.");
    const id = state.user.id;
    const loans = (state.loans || []).filter(row => row.borrowerId === id || row.lenderId === id);
    const requests = (state.wanted || []).filter(row => row.requesterId === id);
    const offers = (state.offers || []).filter(row => row.borrowerId === id || row.lenderId === id);
    const active = loans.filter(row => !history.includes(row.status));
    const tabList = [["borrowing","Borrowing",active.filter(row => row.borrowerId === id).length],["lending","Lending",active.filter(row => row.lenderId === id).length],["requests","My requests",requests.filter(row => row.status === "open").length],["history","History",loans.filter(row => history.includes(row.status)).length]];
    let content;
    if (activityTab === "requests") {
      const out = offers.filter(offer => offer.lenderId === id);
      content = requests.map(request => '<article class="card act-card"><div class="act-card-top"><div><h3>' + e(request.title) + '</h3><p>' + e(request.description) + '</p></div>' + badge(request.status) + '</div><dl class="act-facts"><div><dt>Needed by</dt><dd>' + e(day(request.neededBy || request.startDate) || "—") + '</dd></div><div><dt>Due</dt><dd>' + e(day(request.dueDate) || "—") + '</dd></div><div><dt>Pickup</dt><dd>' + e(point(state,request.pickupPoint)) + '</dd></div></dl>' + offers.filter(offer => offer.wantedId === request.id).map(offer => offerCard(state,offer)).join("") + (request.status === "open" ? button("close_wanted","wantedId",request.id,"Close request") : '') + '</article>').join("");
      if (out.length) content += '<article class="card act-card"><h3>Offers sent</h3>' + out.map(offer => offerCard(state,offer)).join("") + '</article>';
      content ||= empty("You haven’t posted a request or sent an offer yet.");
    } else {
      const rows = activityTab === "history" ? loans.filter(row => history.includes(row.status)) : active.filter(row => row[activityTab === "lending" ? "lenderId" : "borrowerId"] === id);
      content = rows.map(row => loanCard(state,row)).join("") || empty(activityTab === "history" ? "Completed and closed exchanges will appear here." : "You don’t have any active exchanges here.");
    }
    return '<div class="act-tabs" aria-label="Activity sections">' + tabList.map(([key,text,count]) => '<button type="button" data-tab="' + e(key) + '" aria-pressed="' + (activityTab === key) + '">' + e(text) + '<span>' + count + '</span></button>').join("") + '</div><div class="act-stack">' + content + '</div>';
  }

  function renderMessages(state) {
    if (!state.user) return empty("Sign in to open your conversations.");
    const mine = state.user.id;
    const loans = (state.loans || []).filter(loan => loan.borrowerId === mine || loan.lenderId === mine);
    if (!loans.length) return empty("You’ll see a conversation here once you start an exchange.");
    const current = loans.find(loan => loan.id === selectedLoan) || loans[0];
    const other = loan => loan.lenderId === mine ? loan.borrowerId : loan.lenderId;
    const messages = current.messages || (state.messages || []).filter(message => message.loanId === current.id);
    return '<div class="act-inbox"><aside class="card act-threads" aria-label="Conversations">' + loans.map(loan => '<button type="button" data-thread="' + e(loan.id) + '"' + (current.id === loan.id ? ' aria-current="true"' : '') + '><strong>' + e(item(state,loan.itemId)) + '</strong><span>' + e(name(state,other(loan))) + '</span></button>').join("") + '</aside><article class="card act-conversation"><h3>' + e(item(state,current.itemId)) + '</h3><div class="act-chat">' + (messages.map(message => '<div class="act-message' + (message.senderId === mine ? ' act-message--mine' : '') + '"><span>' + e(name(state,message.senderId)) + ' · ' + e(day(message.createdAt)) + '</span><p>' + e(message.message) + '</p></div>').join("") || empty("No messages yet.")) + '</div><form class="act-form act-compose" data-form="send_message" data-id="' + e(current.id) + '"><label>Message<textarea name="message" rows="2" placeholder="Write a message…" required maxlength="1000"></textarea></label><button class="btn btn-primary">Send</button></form></article></div>';
  }

  function renderNotifications(state) {
    if (!state.user) return empty("Sign in to see your notifications.");
    const rows = (state.notifications || []).filter(row => !row.userId || row.userId === state.user.id);
    return '<div class="act-stack">' + (rows.map(row => '<article class="card act-card act-notice' + (!row.readAt ? ' act-notice--unread' : '') + '"><div><strong>' + e(row.message) + '</strong><p>' + e(day(row.createdAt)) + '</p></div><div class="act-actions">' + (row.loanId ? link("messages","loanId",row.loanId,"Open conversation") : '') + (!row.readAt ? button("read_notification","notificationId",row.id,"Mark as read") : '') + '</div></article>').join("") || empty("You’re all caught up.")) + '</div>';
  }

  function renderProfile(state) {
    const profileId = state.routeParams?.userId || state.profileId;
    const profile = profileId ? (state.users || []).find(user => user.id === profileId) : state.user;
    if (!profile) return empty("This profile is unavailable.");
    const own = state.user?.id === profile.id;
    const reviews = (state.loans || []).flatMap(loan => loan.ratings || []).filter(row => row.revieweeId === profile.id);
    const summary = (state.ratings || []).find(row => row.revieweeId === profile.id);
    const average = summary?.averageRating ?? (reviews.length ? (reviews.reduce((sum,row) => sum + Number(row.score),0) / reviews.length).toFixed(1) : null);
    const count = summary?.ratingCount ?? reviews.length;
    const listings = (state.listings || []).filter(row => row.ownerId === profile.id && (own || row.status === "available"));
    const initials = profile.name.trim().split(/\s+/).slice(0,2).map(word => word[0]).join("").toUpperCase();
    const avatar = profile.avatar ? '<img class="act-avatar" src="' + e(profile.avatar) + '" alt="">' : '<span class="act-avatar" aria-hidden="true">' + e(initials) + '</span>';
    const fields = [["name","Display name"],["usn","USN"],["branch","Branch"],["year","Year"],["residence","Residence"]].map(([key,text]) => '<label>' + e(text) + '<input name="' + key + '" value="' + e(profile[key]) + '" maxlength="80"' + (key === "name" ? " required" : "") + (key === "usn" ? ' placeholder="1RV24CS001" maxlength="12"' : '') + '></label>').join("");
    const form = '<form class="act-form" data-form="update-profile"><div class="act-fields">' + fields + '</div><label>Bio<textarea name="bio" maxlength="1000">' + e(profile.bio) + '</textarea></label><label>Profile photo<input type="file" name="avatar" accept="image/jpeg,image/png,image/webp"></label><div class="act-actions"><button class="btn btn-primary">Save profile</button><button class="btn" type="button" data-edit-profile>Cancel</button></div></form>';
    return '<div class="act-stack"><article class="card act-card"><div class="act-card-top"><div class="act-profile">' + avatar + '<div><h3>' + e(profile.name) + '</h3><p>' + e([profile.branch,profile.year,profile.residence].filter(Boolean).join(" · ")) + '</p><p>' + (profile.verified ? '<span class="act-badge act-badge--accepted">Verified</span> ' : '') + (average !== null ? '★ ' + e(average) + ' · ' + e(count) + (Number(count) === 1 ? ' review' : ' reviews') : 'No reviews yet') + '</p><p>' + e(profile.points ?? "") + (profile.points !== undefined ? ' trust points · ' : '') + record(profile.record) + '</p>' + (own && !profile.usn ? '<p class="act-attention">Add your USN (Edit profile) before you borrow.</p>' : '') + '</div></div>' + (own && !editProfile ? '<button class="btn" type="button" data-edit-profile>Edit profile</button>' : '') + (own ? button("logout","session","","Sign out") : "") + '</div>' + (own && editProfile ? form : profile.bio ? '<p>' + e(profile.bio) + '</p>' : '') + '</article>' + (own && state.trust ? trustCard(state.trust) : '') + '<article class="card act-card"><h3>Listed items</h3>' + (listings.map(row => '<div class="act-offer"><div>' + link("item","id",row.id,row.title) + '<p>' + e(row.condition) + '</p></div>' + badge(row.status) + '</div>').join("") || empty("No items listed.")) + '</article><article class="card act-card"><h3>Reviews</h3>' + (reviews.map(row => '<div class="act-offer"><div><strong>★ ' + e(row.score) + ' · ' + e(name(state,row.reviewerId)) + '</strong><p>' + e(row.comment) + '</p></div><span>' + e(day(row.createdAt)) + '</span></div>').join("") || empty("No written reviews to show.")) + '</article></div>';
  }
  function trustCard(trust) {
    const rows = (trust.ledger || []).map(row => '<div class="act-offer"><div><strong>' + (row.delta > 0 ? "+" : "") + e(row.delta) + '</strong> · ' + e(row.reason) + '</div><span>' + e(day(row.createdAt)) + '</span></div>').join("");
    return '<article class="card act-card"><h3>Trust points</h3><p>You have <strong>' + e(trust.points) + '</strong> points and can have ' + e(trust.limit) + ' items on loan at a time (' + e(trust.active) + ' now).' + (trust.overdue ? ' <strong>Borrowing is paused until you return your overdue item.</strong>' : '') + '</p><p class="act-note">Everyone starts with ' + e(trust.startPoints) + ' points. Lenders set a deposit of up to ' + e(trust.maxDeposit) + ' points per item. It is held while you have the item and comes back when it is returned. On-time returns earn ' + e(trust.onTimeBonus) + ' points, lending earns ' + e(trust.lenderBonus) + ', and late returns cost ' + e(trust.latePenalty) + ' points a day from the deposit. Every three on-time returns raise your loan limit.</p>' + (rows || empty("No points activity yet.")) + '</article>';
  }
  function renderLocations(state) {
    return '<div class="act-location-grid">' + ((state.spots || []).map(spot => '<article class="card act-card"><div class="act-pin" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M20 10c0 5-8 11-8 11S4 15 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.5"/></svg></div><h3>' + e(spot.name) + '</h3><p>' + e(spot.description) + '</p></article>').join("") || empty("Campus pickup locations will appear here.")) + '</div>';
  }

  function renderAdmin(state) {
    if (state.user?.role !== "admin") return empty("Campus administrators can open this page.");
    const tabs = [["members","Members"],["reports","Reports"],["categories","Categories"],["points","Pickup points"]];
    const tabsMarkup = '<div class="act-tabs" aria-label="Administration sections">' + tabs.map(([key,text]) => '<button type="button" data-admin-tab="' + key + '" aria-pressed="' + (adminTab === key) + '">' + text + '</button>').join("") + '</div>';
    if (adminTab === "members") {
      return tabsMarkup + '<div class="act-stack">' + ((state.users || []).map(user => '<article class="card act-card act-notice"><div><h3>' + e(user.name) + '</h3><p>' + e(user.email) + (user.usn ? " · " + e(user.usn) : "") + (user.role === "admin" ? " · Administrator" : "") + " · " + e(user.points) + " points · " + record(user.record) + '</p></div><div class="act-actions">' + badge(user.status || "active") + (user.verified ? badge("Verified") : badge("Unverified")) + (user.role !== "admin" ? button("set-user-verification","id",user.id,user.verified ? "Remove verification" : "Verify member") + button("set-user-status","id",user.id,user.status === "suspended" ? "Restore access" : "Suspend") : '') + '</div></article>').join("") || empty("No members found.")) + '</div>';
    }
    if (adminTab === "reports") {
      return tabsMarkup + '<div class="act-stack">' + ((state.reports || []).map(report => '<article class="card act-card"><div class="act-card-top"><div><h3>' + e(item(state,report.itemId || (state.loans || []).find(loan => loan.id === report.loanId)?.itemId)) + '</h3><p>' + e(name(state,report.reporterId)) + ' · ' + e(day(report.createdAt)) + '</p></div>' + badge(report.status) + '</div><p>' + e(report.reason) + '</p>' + (report.loan ? '<p class="act-note">Loan ' + e(label(report.loan.status)) + ' · ' + depositLine(report.loan) + '</p>' : '') + (report.status === "open" ? '<form class="act-form" data-form="resolve_report" data-id="' + e(report.id) + '"><label>Resolution<textarea name="resolution" maxlength="1000" required></textarea></label>' + (report.loan && report.loan.depositStatus === "held" ? '<label>Deposit points to give the lender (the rest goes back to the borrower)<input type="number" name="forfeitPoints" min="0" max="' + e(report.loan.depositPoints) + '" value="0"></label>' : '') + (report.loan && report.loan.status === "borrowed" ? '<label><input type="checkbox" name="markLost"> Mark the item as lost (closes the loan)</label>' : '') + '<button class="btn btn-primary">Resolve report</button></form>' : '<p>' + e(report.resolution) + '</p>') + '</article>').join("") || empty("There are no reports.")) + '</div>';
    }
    const categories = adminTab === "categories";
    const kind = categories ? "category" : "spot";
    const title = categories ? "category" : "pickup point";
    const rows = categories ? state.categories : state.spots;
    const form = (row) => '<form class="act-form act-inline" data-form="' + (row ? "update-" : "create-") + kind + '" data-id="' + e(row?.id) + '"><label>Name<input name="name" value="' + e(row?.name) + '" maxlength="100" required></label>' + (categories ? '' : '<label>Description<input name="description" value="' + e(row?.description) + '" maxlength="500" required></label>') + '<button class="btn' + (row ? '' : ' btn-primary') + '">' + (row ? "Save" : "Add " + title) + '</button></form>';
    return tabsMarkup + '<div class="act-stack"><article class="card act-card"><h3>Add ' + title + '</h3>' + form() + '</article>' + ((rows || []).map(row => '<article class="card act-card">' + form(row) + '</article>').join("")) + '</div>';
  }

  function asDataUrl(file) {
    return new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error("Couldn’t read the selected image."));
      reader.readAsDataURL(file);
    });
  }

  function render(view,root,state) {
    const heading = headings[view];
    if (!heading) return;
    if (view === "messages" && state.routeParams?.loanId) selectedLoan = state.routeParams.loanId;
    const content = view === "activity" ? renderActivity(state) : view === "messages" ? renderMessages(state) : view === "notifications" ? renderNotifications(state) : view === "profile" ? renderProfile(state) : view === "admin" ? renderAdmin(state) : renderLocations(state);
    root.innerHTML = '<section class="act-page container"><header class="act-header"><h1>' + e(heading[0]) + '</h1>' + (heading[1] ? '<p>' + e(heading[1]) + '</p>' : '') + (view === "activity" && state.user ? '<div class="act-actions act-shortcuts">' + link("messages","","","Messages") + link("notifications","","","Notifications") + '</div>' : '') + '</header>' + content + '</section>';
    const page = root.querySelector(".act-page");
    const chat = page.querySelector(".act-chat");
    if (chat) chat.scrollTop = chat.scrollHeight;
    page.addEventListener("click", async (event) => {
      const target = event.target.closest("button");
      if (!target) return;
      const {act,field,id,actView: nextView,tab,thread,adminTab: nextAdminTab} = target.dataset;
      if (tab || nextAdminTab || thread || target.hasAttribute("data-edit-profile")) {
        if (tab) activityTab = tab;
        if (nextAdminTab) adminTab = nextAdminTab;
        if (thread) {
          selectedLoan = thread;
          $().navigate("messages",{loanId:thread});
          return;
        }
        if (target.hasAttribute("data-edit-profile")) editProfile = !editProfile;
        render(view,root,state);
      } else if (nextView) {
        $().navigate(nextView,field ? {[field]:id} : {});
      } else if (act) {
        const payload = field === "session" ? {} : {[field]:id};
        if (act === "set-user-verification" || act === "set-user-status") {
          const user = state.users.find(row => row.id === id);
          if (act === "set-user-verification") payload.verified = !user.verified;
          else payload.status = user.status === "suspended" ? "active" : "suspended";
        }
        target.disabled = true;
        try {
          await $().action(act,payload);
          if (act === "logout") {
            editProfile = false;
            selectedLoan = "";
            activityTab = "borrowing";
            $().navigate("home");
          } else {
            $().render();
          }
        } catch (error) {
          $().toast(error.message);
        } finally {
          target.disabled = false;
        }
      }
    });
    page.addEventListener("submit", async (event) => {
      const form = event.target;
      if (!form.dataset.form) return;
      event.preventDefault();
      const type = form.dataset.form;
      const payload = {};
      const id = form.dataset.id;
      if (id) {
        const idField = type === "resolve_report" ? "reportId" : type.startsWith("update-") ? "id" : "loanId";
        payload[idField] = id;
      }
      const submit = form.querySelector('button:not([type="button"])');
      if (submit) submit.disabled = true;
      try {
        for (const [field,value] of new FormData(form)) {
          if (value instanceof File) {
            if (value.size) {
              if (!["image/jpeg","image/png","image/webp"].includes(value.type) || value.size > 2 * 1024 * 1024) throw new Error("Select a JPEG, PNG, or WebP image up to 2 MB.");
              payload[field] = await asDataUrl(value);
            } else if (field === "avatar") {
              payload[field] = state.user.avatar || "";
            }
          } else {
            payload[field] = field === "score" ? Number(value) : value.trim();
          }
        }
        const wasEditing = editProfile;
        if (type === "update-profile") editProfile = false;
        try {
          await $().action(type,payload);
          $().render();
        } catch (error) {
          editProfile = wasEditing;
          throw error;
        }
      } catch (error) {
        $().toast(error.message);
      } finally {
        if (submit) submit.disabled = false;
      }
    });
  }

  window.Activity = {render};
})();
