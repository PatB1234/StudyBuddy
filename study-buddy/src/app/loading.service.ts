import { Injectable } from '@angular/core';
import { BehaviorSubject, Subscription, interval } from 'rxjs';
import { STILL_WORKING_INTERVAL_MS, stillWorkingMessage } from './still-working';

@Injectable({ providedIn: 'root' })
export class LoadingService {
    // Mostly responsible for handling the overlay effect when the flashcards are loading and stuff
    // The overlay exists on the whole page, it is just activated or deactivated as needed by the respective page
    private _isLoading = new BehaviorSubject<boolean>(false);
    private _message = new BehaviorSubject<string>('');
    private _hint = new BehaviorSubject<string>('');
    private hintTimer?: Subscription;

    isLoading$ = this._isLoading.asObservable();
    message$ = this._message.asObservable();
    hint$ = this._hint.asObservable();

    start(message: string): void {
        this._message.next(message);
        this._isLoading.next(true);
        this.resetHint();
        this.hintTimer = interval(STILL_WORKING_INTERVAL_MS)
            .subscribe(tick => this._hint.next(stillWorkingMessage(tick + 1)));
    }

    stop(): void {
        this._isLoading.next(false);
        this.resetHint();
    }

    private resetHint(): void {
        this.hintTimer?.unsubscribe();
        this.hintTimer = undefined;
        this._hint.next('');
    }
}
