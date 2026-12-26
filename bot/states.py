from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class SearchState(StatesGroup):
    waiting_query = State()


class CheckoutState(StatesGroup):
    name = State()
    phone = State()
    delivery_type = State()
    address_or_metro = State()
    preferred_time = State()
    comment = State()
    payment_method = State()
    confirm = State()


class AdminCategoryState(StatesGroup):
    add_name = State()
    rename_name = State()
    sort_order = State()


class AdminProductState(StatesGroup):
    category = State()
    name = State()
    photo = State()
    weight = State()
    vv_price = State()
    our_price = State()
    description = State()
    confirm = State()
    edit_value = State()
    search_query = State()


class AdminOrderState(StatesGroup):
    cancel_reason = State()
    change_metro = State()


class AdminSettingsState(StatesGroup):
    delivery_cost = State()
    welcome_text = State()
    help_text = State()
    referral_percent = State()
    referral_max_pay_percent = State()


class AdminReferralState(StatesGroup):
    set_user_target = State()
    set_user_percent = State()
