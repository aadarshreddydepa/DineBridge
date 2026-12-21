# DineBridge | Figma functional brief

Create a connected restaurant ordering and service experience with two portals. Guests use the guest portal to order from their table, request help, track food, play games and pay. Restaurant employees use the staff portal to manage the same visit from seating through settlement.

## How a restaurant visit works

A restaurant group can operate multiple outlets. Each outlet has its own menu, tables, staff assignments and service settings. Each physical table has a reusable QR code. A visit begins when a party starts using the table and ends when staff close it.

Several guests can scan the same code during a visit. Each phone has a private basket. Once an order is submitted, everyone at the table can see the items and notes, including orders entered by staff. All orders contribute to one table bill. When the visit ends, previous guests cannot place orders for the next party.

Changes appear across the relevant guest and staff screens automatically. If the live connection drops, the system checks for updates periodically and refreshes the shared information when the connection returns.

## Guest portal

### Join a table and browse the menu

Guests scan the QR code without creating an account. They can confirm the restaurant and table, browse categories, search dishes and filter by dietary preference. Dish details include photos, description, price, available options, dietary information and allergens where supplied.

Guests can select a variant, choose a quantity, add a kitchen note and edit or remove items before submitting. The basket retains unfinished selections. If a price changes or an item sells out, the guest can review the affected item and update the basket. If access expires, the guest can scan the table code again.

### Place and track orders

Each outlet chooses one of three rules for starting a visit.

- **No check** sends the first order directly to the kitchen.
- **Confirm the first order** holds it until a staff member accepts or rejects it.
- **Team opens the table** lets guests ask staff to open the table while keeping their basket intact.

Guests can tell whether an order is still in their basket, waiting for staff approval or already with the kitchen. Under **Our table**, they can follow every submitted order by time and reference. Progress includes Waiting, Received, Being prepared, Ready soon and Completed. Individual dishes can be prepared and served at different times. Guests can also see estimated ready times when available, cancelled quantities and the running bill estimate.

### Request service

Tapping **Call waiter** immediately sends a request. Guests can add Water, Cutlery, Something else or a note to the existing call. Closing the request details leaves the call active. Once a waiter responds, guests see the waiter’s first name. They can also request the bill separately.

### Play table games

When games are enabled and the visit is eligible, guests can choose a nickname, start or join a game, wait for other players, take turns and see results. Games include Pairs, Four in a Row, Quick Quiz and Quiz Duel. Quiz Duel allows competition between tables when the restaurant permits it. Guests can return to their orders during play.

### Pay and receive a receipt

Guests can review the table estimate and, once issued, the final bill. The bill identifies the seller, ordered items, adjustments, charges, taxes, total, payments and outstanding balance.

When online payments are enabled, guests can pay through Razorpay. Depending on outlet settings, they can pay part of the balance and add a tip. If two guests contribute, each confirmed payment updates the shared balance. A pending payment can be checked before anyone tries again. The system distinguishes cancelled, failed, pending, confirmed and refunded payments.

Guests can open the issued PDF and, where available, request a copy by email or WhatsApp with explicit consent. Receipt delivery has its own status. A failed delivery can be retried without repeating payment.

## Staff portal

Staff sign in, select an assigned outlet and access the functions allowed by their roles. A person may hold multiple roles. Switching outlets changes the available data and permissions. Staff can set a password through a one-time link, change their password and sign out of other sessions. Users without an active assignment cannot access restaurant operations.

### Floor management

Owners and managers monitor occupancy, free tables, active visits, unattended requests and staff on duty. They can search and filter tables, identify work needing attention and assign requests to available waiters.

Staff with permission can seat a party, open a table, confirm or reject the first order and enter orders for guests. Managers can move a party to a free table. Staff can release an empty table, but a live order prevents simple release.

### Waiter service

Waiters go on duty, select the tables they cover and manage assigned or unclaimed tasks. They can acknowledge a guest call with **On my way**, mark it **Done** or hand it back. If two waiters claim the same task, the second learns who took it.

When the kitchen marks food ready, the waiter claims the delivery with **Got it** and confirms **Served** after delivery. Food prepared after the waiter collected the first batch remains a separate task. Waiters can also enter orders on behalf of a table and retain the draft until they submit or discard it.

### Kitchen operations

Kitchen staff receive a ticket for each accepted order with the table, order reference, elapsed time, quantities, variants and preparation notes. New orders can trigger a sound alert. Staff can start preparation or mark food ready for an entire ticket, one dish or part of a quantity. They can undo a recent mistake. Marking food ready creates delivery work for the waiter. The order is completed once all quantities are served or cancelled.

### Tables, billing and payments

Cashiers and authorized managers can find a visit, review items, begin checkout and issue a bill. Checkout pauses ordering. Staff can reopen ordering where permitted, enter an optional buyer GSTIN, print or share the bill and use an external point-of-sale workflow where configured.

Staff can record cash, offline UPI, offline card or other payments, combine payment methods, enter references and calculate cash change. Verified online payments count toward the same balance. Authorized staff can apply adjustments, void a bill with a reason, issue credit notes, process refunds and return tips while retaining the original transaction history.

## Restaurant administration

- **Menu management** covers categories, dishes, variants, pricing, availability, dietary details, photos and optional AI assistance for descriptions.
- **Table management** covers creating tables, setting seating capacity, printing QR codes and replacing an existing code.
- **Outlet settings** control restaurant identity, ordering availability, kitchen pace, visit rules, games, legal information, taxes, billing and online payment setup. Merchants can test payment configuration before enabling guest checkout.
- **Team management** lets authorized users add staff, assign outlets and roles, deactivate access and issue password setup or reset links.
- **Reports** cover sales, collections, taxes, item performance, rush hours, kitchen and service times, table turnover, staff activity, discounts and cancellations. Users can select dates, compare periods, group results by day, week or month and export supported reports as CSV. Authorized owners can review selected reports across outlets.

## Example of a complete visit

Two guests scan the code at Table T6. One orders two Veg Biryanis at ₹240 each and one Lime Soda at ₹80. The waiter accepts the first order. Both guests see it under Our table. The kitchen prepares the soda first, and the waiter delivers it while the biryanis are still cooking.

The second guest requests water. Ravi acknowledges the call, brings water and closes the request. After the biryanis are served, the guests request the bill. The cashier issues a ₹560 bill with tax included and no additional charges. One guest pays ₹300 online. After verification, the remaining balance becomes ₹260. The cashier records ₹260 in cash, closes the visit and makes T6 available for the next party. The guests can access their receipt.

The design should be Modern and Professional.
